# Copyright 2026 Terradue
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""transpiler-mate plugin for CWL to OGC API - Records."""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from datetime import date, datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Protocol, runtime_checkable
from urllib.parse import unquote, urlsplit

from giturlparse import parse as parse_git_url
from loguru import logger
from pydantic import (
    AfterValidator,
    AnyHttpUrl,
    AnyUrl,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
)
from pystac import Link
from pystac.extensions.application import ApplicationExtension
from pystac.extensions.file import FileExtension
from pystac.extensions.ogc_record import (
    Contact,
    ContactDetail,
    Language,
    NamedContact,
    OGCRecord,
    OrganizationContact,
    Theme,
    ThemeConcept,
)
from pystac.extensions.scientific import Publication, ScientificExtension, doi_to_url
from pystac.extensions.timestamps import TimestampsExtension
from pystac.extensions.vcs import VcsExtension
from pystac.extensions.version import VersionExtension
from requests import RequestException, Session
from transpiler_mate.api import (
    AuthorRole,
    ContributorRole,
    CreativeWork,
    DefinedTerm,
    Organization,
    Person,
    PluginExecutionError,
    SoftwareApplication,
    transpiler_plugin,
)

if TYPE_CHECKING:
    from transpiler_mate.api import TranspilerContext


__DEFAULT_LANGUAGE__: Language = Language(code="en-US", name="English (United States)")


def _normalize_doi(value: str) -> str:
    """Normalize a DOI name, doi: identifier, or DOI resolver URL.

    This checks syntax only; it does not resolve the DOI or prove registration.

    Raises:
        ValueError: If the value is not a supported DOI representation.
    """
    value = value.strip()
    if value.lower().startswith("doi:"):
        value = value[4:]
    elif value.lower().startswith(("https://", "http://")):
        parsed = urlsplit(value)
        if parsed.netloc.lower() not in {"doi.org", "dx.doi.org"}:
            raise ValueError("Expected a doi.org resolver URL")
        if parsed.query or parsed.fragment:
            raise ValueError("DOI resolver URLs must not have a query or fragment")
        value = unquote(parsed.path.lstrip("/"))
    if not re.fullmatch(r"10\.[0-9]{4,9}/[^\s]+", value):
        raise ValueError("Expected a DOI name such as 10.1234/example")
    return value


DOI = Annotated[str, AfterValidator(_normalize_doi)]
NonEmptyText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


def _repository_reference(url: str) -> tuple[str, str, str]:
    """Split recognized GitHub/GitLab browser URLs into repository, kind, and ref.

    Tree URLs must name the ref itself, without a subdirectory. Blob URLs
    use the first path segment as the ref; encode slashes within ref names.
    """
    parsed = urlsplit(url)
    pattern = (
        r"(/[^/]+/[^/]+)/(tree|blob|commit|releases/tag)/(.+)"
        if parsed.hostname == "github.com"
        else r"(.+)/-/(tree|blob|commit|tags|releases)/(.+)"
    )
    match = re.fullmatch(pattern, parsed.path)
    if match is None:
        return url, "", ""
    repository, kind, reference = match.groups()
    if kind == "blob":
        reference = reference.split("/", 1)[0]
    return parsed._replace(path=repository).geturl(), kind, unquote(reference)


def _validate_repository_url(value: str) -> str:
    """Accept public repository URLs and Git remotes, without embedded secrets.

    Raises:
        ValueError: If the URL is malformed, local, or contains credentials,
            query parameters, or a fragment.
    """
    value = value.strip()
    parsed = urlsplit(value)
    if parsed.query or parsed.fragment or re.search(r"\s", value):
        raise ValueError("Repository URLs must not contain whitespace, queries, or fragments")
    if parsed.password or (parsed.scheme in {"http", "https"} and parsed.username):
        raise ValueError("Repository URLs must not contain credentials")
    repository, _, _ = _repository_reference(value)
    if parse_git_url(repository).valid:
        return value
    # Preserve previously accepted public repository landing pages.
    if parsed.scheme in {"http", "https"}:
        return str(AnyHttpUrl(value))
    raise ValueError("Expected a public repository URL or a Git remote")


class CWL2OGCAPIRecordsOptions(BaseModel):
    """Options accepted by the CWL to OGC API - Records plugin."""

    model_config = ConfigDict(extra="forbid")

    output: Path = Field(default=Path("ogc-record.json"), description="The output file path")

    application_url: AnyHttpUrl | None = Field(
        default=None, description="HTTP(S) URL to execute the CWL application via JSON"
    )
    repository_url: Annotated[str, AfterValidator(_validate_repository_url)] | None = Field(
        default=None,
        description="Public repository URL or Git remote, optionally identifying a ref",
    )
    manifest_url: AnyHttpUrl | None = Field(
        default=None, description="CodeMeta or dependency manifest URL"
    )
    application_input_url: AnyHttpUrl | None = Field(
        default=None, description="Example input parameters URL"
    )
    version_history_url: AnyHttpUrl | None = Field(
        default=None, description="Release history or changelog URL"
    )
    workflow_citation: NonEmptyText | None = Field(
        default=None, description="Recommended citation for the workflow itself"
    )
    publication_dois: list[DOI] = Field(
        default_factory=list, description="DOIs of papers describing the workflow"
    )


@runtime_checkable
class _ResolverWithSession(Protocol):
    """Describe the runtime's private session needed for authenticated source access."""

    _session: Session


def _add_file_metadata(context: TranspilerContext, link: Link, record: OGCRecord) -> None:
    """Fetch the source again through the resolver and describe its returned bytes.

    The resolver session is borrowed and remains open. File metadata describes
    this second fetch, which may differ from the original input if it changed.

    Raises:
        PluginExecutionError: If the resolver has no session or retrieval fails.
    """
    resolver = context.resolver
    if not isinstance(resolver, _ResolverWithSession):
        raise PluginExecutionError("File metadata requires a resolver with a _session")
    checksum = hashlib.sha256()
    size = 0
    try:
        # Reuse the runtime's authenticated adapters for every supported scheme.
        response = resolver._session.get(str(context.source), stream=True, timeout=30)
        try:
            response.raise_for_status()
            for chunk in response.iter_content(chunk_size=65536):
                checksum.update(chunk)
                size += len(chunk)
            last_modified = response.headers.get("Last-Modified")
        finally:
            response.close()
    except (RequestException, OSError) as exc:
        raise PluginExecutionError("Unable to retrieve application file metadata") from exc
    # Multihash prefix: SHA2-256 (0x12), followed by its 32-byte digest length.
    FileExtension.ext(link, add_if_missing=True).apply(
        checksum="1220" + checksum.hexdigest(), size=size
    )
    _add_publication_metadata(record, last_modified)


def _add_publication_metadata(record: OGCRecord, last_modified: str | None) -> None:
    """Use a valid HTTP modification date as a publication-time approximation.

    Missing or malformed dates leave the record unchanged. This fallback reflects
    source modification, not an independently verified first publication event.
    """
    if not last_modified:
        return
    try:
        published = _to_datetime(parsedate_to_datetime(last_modified)).astimezone(timezone.utc)
    except (ValueError, OverflowError):
        logger.debug("Ignoring invalid Last-Modified header for publication metadata")
        return
    TimestampsExtension.ext(record, add_if_missing=True).published = published


def _add_application_metadata(
    context: TranspilerContext, options: CWL2OGCAPIRecordsOptions, target: OGCRecord | Link
) -> None:
    """Add STAC Application Extension metadata."""
    app_ext = ApplicationExtension.ext(target, add_if_missing=isinstance(target, OGCRecord))
    app_ext.apply(
        container="Common Workflow Language", entrypoint=context.process_id, languages=["cwl"]
    )

    if isinstance(target, OGCRecord):
        source = context.source
        if source:
            link = Link("application", str(source), media_type="application/cwl")

            _add_application_metadata(context, options, link)
            target.add_link(link)
            _add_file_metadata(context, link, target)

        if options.application_url:
            application_url_link = Link(
                "application", str(options.application_url), media_type="application/json"
            )

            application_url_ext = ApplicationExtension.ext(application_url_link)
            application_url_ext.container = "HTTP"

            target.add_link(application_url_link)

        for relation, target_obj in (
            ("manifest", options.manifest_url),
            ("application-input", options.application_input_url),
        ):
            if target_obj is not None:
                target.add_link(Link(relation, str(target_obj)))


def _add_scientific_metadata(
    metadata: SoftwareApplication, options: CWL2OGCAPIRecordsOptions, record: OGCRecord
) -> None:
    """Keep the workflow's own DOI distinct from papers describing it."""
    doi = None
    if metadata.identifier:
        try:
            doi = _normalize_doi(str(metadata.identifier))
        except ValueError:
            # A generic software identifier is valid metadata, but not a DOI.
            logger.debug(f"Skipping non-DOI software identifier: {metadata.identifier}")

    if not (doi or options.workflow_citation or options.publication_dois):
        return

    ScientificExtension.ext(record, add_if_missing=True).apply(
        doi=doi, citation=options.workflow_citation
    )

    if options.publication_dois:
        # PySTAC's publications setter adds cite-as links for papers too.
        # Reserve cite-as for the workflow and link describing papers as related.
        publication_dois = list(dict.fromkeys(options.publication_dois))
        record.properties["sci:publications"] = [
            Publication(doi=value, citation=None).to_dict() for value in publication_dois
        ]
        for publication_doi in publication_dois:
            record.add_link(Link("related", doi_to_url(publication_doi)))


def _add_workflow_extensions(
    context: TranspilerContext, options: CWL2OGCAPIRecordsOptions, record: OGCRecord
) -> None:
    """Enrich a workflow definition without inventing execution provenance."""
    version = context.metadata.software_version.strip()
    if version or options.version_history_url:
        version_extension = VersionExtension.ext(record, add_if_missing=True)
        if version:
            version_extension.version = version
        if options.version_history_url:
            record.add_link(Link("version-history", str(options.version_history_url)))


def _theme_concept(term: DefinedTerm, code: str) -> ThemeConcept:
    concept = ThemeConcept(id=code)
    if term.name:
        concept["title"] = term.name
    if term.description:
        concept["description"] = term.description
    return concept


def _to_datetime(value: date | datetime) -> datetime:
    if isinstance(value, datetime):
        if value.tzinfo:
            return value
        return value.replace(tzinfo=timezone.utc)
    return datetime.combine(value, datetime.min.time(), tzinfo=timezone.utc)


def _add_kw_themes(metadata: SoftwareApplication, record: OGCRecord) -> None:
    """Populate keywords and group complete defined terms by their scheme."""
    record.keywords = []
    record.themes = []
    themes: dict[AnyUrl, Theme] = {}

    if metadata.keywords:
        for raw_keyword in (
            metadata.keywords if isinstance(metadata.keywords, list) else [metadata.keywords]
        ):
            if isinstance(raw_keyword, str):
                record.keywords.append(raw_keyword)
            elif (
                isinstance(raw_keyword, DefinedTerm)
                and raw_keyword.in_defined_term_set
                and raw_keyword.term_code
            ):
                scheme: AnyUrl = raw_keyword.in_defined_term_set
                theme = themes.get(scheme)

                if theme is None:
                    theme = Theme(scheme=str(scheme), concepts=[])
                    themes[scheme] = theme

                theme["concepts"].append(_theme_concept(raw_keyword, raw_keyword.term_code))

        record.themes.extend(themes.values())


def _add_help_links(metadata: SoftwareApplication, record: OGCRecord) -> None:
    """Add help links for software documentation with a URL."""
    if metadata.software_help is None:
        return
    for creative_work in (
        metadata.software_help
        if isinstance(metadata.software_help, list)
        else [metadata.software_help]
    ):
        if creative_work.url:
            record.add_link(
                Link(rel="help", target=str(creative_work.url), title=creative_work.name)
            )


def _to_contact(
    agent: Person | AuthorRole | ContributorRole | Organization, responsibility: str
) -> Contact:
    """Map a resource participant without treating responsibilities as job positions.

    The source property supplies the base responsibility. Explicit role names
    supplement it, preserving custom labels and normalizing common roles.
    """
    roles = [responsibility]
    if isinstance(agent, (AuthorRole, ContributorRole)):
        role_name = agent.role_name.strip()
        if role_name.casefold() in {"author", "contributor", "publisher", "maintainer"}:
            role_name = role_name.casefold()
        if role_name and role_name not in roles:
            roles.append(role_name)
        agent = agent.author if isinstance(agent, AuthorRole) else agent.contributor

    return _participant_contact(agent, roles)


def _participant_contact(agent: Person | Organization, roles: list[str]) -> Contact:
    """Map participant identity and contact details, omitting unavailable fields."""
    contact: Contact
    if isinstance(agent, Organization):
        contact = OrganizationContact(organization=agent.name, roles=roles)
    else:
        contact = NamedContact(name=agent.full_name, roles=roles)
        affiliations = (
            agent.affiliation
            if isinstance(agent.affiliation, list)
            else ([agent.affiliation] if agent.affiliation is not None else [])
        )
        if affiliations:
            contact["organization"] = affiliations[0].name
    if agent.identifier is not None:
        contact["identifier"] = str(agent.identifier)
    if agent.email:
        emails = agent.email if isinstance(agent.email, list) else [agent.email]
        contact["emails"] = [ContactDetail(value=email) for email in emails]
    return contact


def _to_contacts(metadata: SoftwareApplication) -> list[Contact]:
    """Return authors, contributors, and publisher with their resource responsibilities."""
    authors = metadata.author if isinstance(metadata.author, list) else [metadata.author]
    contacts = [_to_contact(author, "author") for author in authors]
    if metadata.contributor is not None:
        contributors = (
            metadata.contributor
            if isinstance(metadata.contributor, list)
            else [metadata.contributor]
        )
        contacts.extend(_to_contact(contributor, "contributor") for contributor in contributors)
    if metadata.publisher is not None:
        contacts.append(_to_contact(metadata.publisher, "publisher"))
    return contacts


def _add_vcs_metadata(options: CWL2OGCAPIRecordsOptions, record: OGCRecord) -> None:
    """Add a repository link with VCS v0.1.0 metadata inferred without network access.

    Plain remotes identify Git only. Browser tree/blob refs are treated as
    branches unless they are full commit hashes or explicit ``refs/tags/``
    refs. Release/tag and commit URLs identify tags and revisions explicitly.
    """
    if options.repository_url is None:
        return

    link = Link("vcs", options.repository_url)
    record.add_link(link)

    repository, kind, reference = _repository_reference(options.repository_url)
    if not parse_git_url(repository).valid:
        return

    link_vcs_extension = VcsExtension.ext(link, add_if_missing=True)
    link_vcs_extension.vcs_type = "git"
    record_vcs_extension = VcsExtension.ext(record, add_if_missing=True)
    record_vcs_extension.vcs_type = "git"
    if not reference:
        return
    if kind in {"releases/tag", "tags", "releases"}:
        link_vcs_extension.tag = reference
    elif kind == "commit" or re.fullmatch(r"[0-9a-fA-F]{40}|[0-9a-fA-F]{64}", reference):
        link_vcs_extension.revision = reference
    elif reference.startswith("refs/tags/"):
        link_vcs_extension.tag = reference.removeprefix("refs/tags/")
    else:
        link_vcs_extension.branch = reference.removeprefix("refs/heads/")

    record_vcs_extension.apply(
        vcs_type=link_vcs_extension.vcs_type,
        branch=link_vcs_extension.branch,
        revision=link_vcs_extension.revision,
        tag=link_vcs_extension.tag,
    )


@transpiler_plugin(
    name="cwl2ogcrecords",
    description="CWL to OGC API - Records Transpiler-Mate Plugin.",
    options_model=CWL2OGCAPIRecordsOptions,
)
def cwl2ogcrecords(context: TranspilerContext, options: CWL2OGCAPIRecordsOptions) -> None:
    """CWL to OGC API - Records Transpiler-Mate Plugin."""
    logger.info("Converting input CWL to OGC API - Records...")

    record: OGCRecord = OGCRecord(
        id=context.process_id if context.process_id else f"urn:uuid:{uuid.uuid4()}",
    )
    record.created = _to_datetime(context.metadata.date_created)
    record.updated = _to_datetime(datetime.now(timezone.utc))
    record.title = context.metadata.name
    record.description = context.metadata.description if context.metadata.description else None
    record.language = __DEFAULT_LANGUAGE__
    record.resource_languages = [__DEFAULT_LANGUAGE__]

    record.license = ": ".join(
        [
            (str(license.identifier) if isinstance(license, CreativeWork) else str(license))
            for license in (
                context.metadata.license
                if isinstance(context.metadata.license, list)
                else [context.metadata.license]
            )
        ]
    )

    record.contacts = _to_contacts(context.metadata)

    _add_application_metadata(context, options, record)
    _add_kw_themes(context.metadata, record)
    _add_help_links(context.metadata, record)
    _add_workflow_extensions(context, options, record)
    _add_scientific_metadata(context.metadata, options, record)
    _add_vcs_metadata(options, record)

    logger.success("Input CWL successfully converted to OGC API - Records!")

    try:
        options.output.parent.mkdir(parents=True, exist_ok=True)
        logger.info(f"Serializing OGC API - Records metadata to {options.output.absolute()}")

        with options.output.open("w") as output_stream:
            json.dump(
                record.to_dict(include_self_link=False),
                output_stream,
                indent=2,
            )

        logger.success(
            f"OGC API - Records metadata successfully serialized to {options.output.absolute()}"
        )
    except Exception as e:
        raise PluginExecutionError(
            f"An error occurred when serializing to {options.output.absolute()}, see nested exception"
        ) from e

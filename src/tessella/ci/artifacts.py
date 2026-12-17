"""Download what `tessella snapshot` left on a CI run: the database and its screenshots.

Understands links to GitHub Actions, GitLab CI, Azure DevOps, Jenkins and CircleCI runs, and for
any other CI a file or folder you downloaded. The link is the permission: only its API host, and
the storage host that host redirects to, are contacted, for this one download. Tokens come from
the environment and go only to the provider's own hosts."""

from __future__ import annotations

import base64
import io
import json
import os
import re
import shutil
import subprocess
import zipfile
from pathlib import Path, PurePosixPath
from urllib.parse import parse_qs, quote, urljoin, urlsplit

from tessella.safety import net

ARTIFACT = "tessella-db"  # the name CI publishes it under
DATABASE = "tessella.sqlite"
_LIMIT = 1024 * 1024 * 1024  # a run's results are megabytes; this stops a wrong link early
# Where providers keep the bytes. A redirect anywhere else is refused.
_STORAGE = (".blob.core.windows.net", ".githubusercontent.com", ".visualstudio.com", ".amazonaws.com",
            ".storage.googleapis.com", ".circle-artifacts.com")


# The CI services everyone uses. A run link on any other host (GitHub Enterprise, a self-hosted
# GitLab, Jenkins) gets a token only when that host is in network.allow: otherwise a link from
# an email could send your token to whoever made the link.
_KNOWN_HOSTS = ("github.com", "gitlab.com", "dev.azure.com", "app.circleci.com")


class NoAccess(RuntimeError):
    """A token is missing or was refused; the message says which one."""


def _basic_auth(user: str, secret: str) -> str:
    """An HTTP Basic Authorization header value."""
    return "Basic " + base64.b64encode(f"{user}:{secret}".encode()).decode()


def _env_secret(*names: str) -> str:
    """The first of these environment variables that is set. Raises NoAccess naming the first one
    when none is."""
    for name in names:
        if os.environ.get(name):
            return os.environ[name]
    raise NoAccess(f"Set {names[0]} in your environment to download from this CI.")


def _github_token() -> str:
    """A GitHub token from GITHUB_TOKEN, GH_TOKEN or the gh command line. Raises NoAccess when
    there is none."""
    for name in ("GITHUB_TOKEN", "GH_TOKEN"):
        if os.environ.get(name):
            return os.environ[name]
    gh = shutil.which("gh")
    if gh:
        done = subprocess.run([gh, "auth", "token"], capture_output=True, text=True, check=False)
        if done.returncode == 0 and done.stdout.strip():
            return done.stdout.strip()
    raise NoAccess("Set GITHUB_TOKEN (a token with read access to Actions) or sign in with `gh auth login`.")


def _get(url: str, headers: dict[str, str], own_hosts: tuple[str, ...]) -> bytes:
    """GET with redirects by hand: a token goes only to the provider's own hosts, and each
    host is admitted for this one request."""
    for _ in range(6):
        host = urlsplit(url).hostname or ""
        if not (host in own_hosts or host.endswith(_STORAGE)):
            raise net.EgressBlocked(f"refused a redirect to {host}")
        sent = headers if host in own_hosts or host.endswith(".visualstudio.com") else {}
        with net.client([host], timeout=120, headers=sent) as c, c.stream("GET", url) as r:
            if r.is_redirect:
                url = urljoin(url, r.headers["location"])
                continue
            if r.status_code in (401, 403):
                raise NoAccess(f"{host} refused the token (HTTP {r.status_code}).")
            if r.status_code == 404:
                raise FileNotFoundError(f"not found on {host}; the artifact may have expired.")
            r.raise_for_status()
            return _read_limited(r)
    raise ValueError("too many redirects")


def _read_limited(response) -> bytes:
    """The response body, refusing one larger than a Tessella run can be."""
    body = bytearray()
    for chunk in response.iter_bytes():
        body += chunk
        if len(body) > _LIMIT:
            raise ValueError("that download is too large to be a Tessella run")
    return bytes(body)


def _get_json(url: str, headers: dict[str, str], own_hosts: tuple[str, ...]):
    """A download parsed as JSON."""
    return json.loads(_get(url, headers, own_hosts))


def _from_github(url, link_parts) -> list[bytes]:
    """The tessella-db artifact of a GitHub Actions run, as a zip."""
    parts = urlsplit(url)
    api = "https://api.github.com" if parts.hostname == "github.com" else f"https://{parts.netloc}/api/v3"
    headers = {"Authorization": f"Bearer {_github_token()}", "Accept": "application/vnd.github+json"}
    own_hosts = (urlsplit(api).hostname, )
    listing = _get_json(f"{api}/repos/{link_parts['repo']}/actions/runs/{link_parts['run']}/artifacts?name={ARTIFACT}", headers, own_hosts)
    found = [a for a in listing.get("artifacts", []) if not a.get("expired")]
    if not found:
        raise FileNotFoundError(f"run {link_parts['run']} has no {ARTIFACT} artifact, or it has expired")
    return [_get(found[0]["archive_download_url"], headers, own_hosts)]


def _from_gitlab(url, link_parts) -> list[bytes]:
    """The artifacts of a GitLab job, or of every job of a pipeline that has them, as zips."""
    parts = urlsplit(url)
    api = f"https://{parts.netloc}/api/v4/projects/{quote(link_parts['project'], safe='')}"
    headers = {"PRIVATE-TOKEN": _env_secret("GITLAB_TOKEN")}
    own_hosts = (parts.hostname, )
    if link_parts.get("job"):
        ids = [link_parts["job"]]
    else:
        jobs = _get_json(f"{api}/pipelines/{link_parts['pipeline']}/jobs?per_page=100", headers, own_hosts)
        ids = [j["id"] for j in jobs if any(a.get("file_type") == "archive" for a in j.get("artifacts", []))]
    return [_get(f"{api}/jobs/{i}/artifacts", headers, own_hosts) for i in ids]


def _from_azure(url, link_parts) -> list[bytes]:
    """The tessella-db artifact of an Azure DevOps build, as a zip."""
    parts = urlsplit(url)
    build = parse_qs(parts.query).get("buildId", [""])[0]
    if not build.isdigit():
        raise ValueError("that Azure DevOps link has no buildId")
    headers = {"Authorization": _basic_auth("", _env_secret("AZURE_DEVOPS_PAT", "AZURE_DEVOPS_EXT_PAT"))}
    own_hosts = (parts.hostname, "dev.azure.com")
    base = f"https://{parts.netloc}/{link_parts['path']}/_apis/build/builds/{build}/artifacts"
    found = _get_json(f"{base}?artifactName={ARTIFACT}&api-version=7.1", headers, own_hosts)
    return [_get(found["resource"]["downloadUrl"], headers, own_hosts)]


def _from_jenkins(url, link_parts) -> list[bytes]:
    """Every artifact of a Jenkins build, as one zip."""
    parts = urlsplit(url)
    headers = {"Authorization": _basic_auth(_env_secret("JENKINS_USER"), _env_secret("JENKINS_TOKEN"))}
    return [_get(f"{parts.scheme}://{parts.netloc}{link_parts['build']}/artifact/*zip*/archive.zip", headers, (parts.hostname, ))]


def _from_circleci(_url, link_parts) -> list[tuple[str, bytes]]:
    """The database and screenshots of a CircleCI job, as (path, bytes) pairs."""
    vcs = {"github": "gh", "bitbucket": "bb"}.get(link_parts["vcs"], link_parts["vcs"])
    headers = {"Circle-Token": _env_secret("CIRCLE_TOKEN")}
    own_hosts = ("circleci.com", )
    items = _get_json(f"https://circleci.com/api/v2/project/{vcs}/{link_parts['slug']}/{link_parts['job']}/artifacts", headers, own_hosts)
    return [(i["path"], _get(i["url"], headers, own_hosts)) for i in items.get("items", [])
            if i["path"].endswith(DATABASE) or "/screenshots/" in f"/{i['path']}"]


_PROVIDERS = (
    (re.compile(r"/(?P<repo>[^/]+/[^/]+)/actions/runs/(?P<run>\d+)"), _from_github),
    (re.compile(r"/(?P<project>.+?)/-/pipelines/(?P<pipeline>\d+)"), _from_gitlab),
    (re.compile(r"/(?P<project>.+?)/-/jobs/(?P<job>\d+)"), _from_gitlab),
    (re.compile(r"/(?P<path>.+?)/_build/results"), _from_azure),
    (re.compile(r"/pipelines/(?P<vcs>[^/]+)/(?P<slug>[^/]+/[^/]+)/\d+/workflows/[^/]+/jobs/(?P<job>\d+)"), _from_circleci),
    (re.compile(r"(?P<build>(?:/[^/]+)*?/job/[^/]+(?:/job/[^/]+)*/\d+)"), _from_jenkins),
)


def _provider_for(link: str):
    """The download function for a CI run link, and the parts of the link it needs. Raises
    ValueError for a link it does not know."""
    parts = urlsplit(link)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError(f"not a link to a CI run: {link}")
    for pattern, provider in _PROVIDERS:
        link_parts = pattern.match(parts.path)
        if link_parts:
            return provider, link_parts.groupdict()
    raise ValueError("not a CI run link Tessella knows. Download the "
                     f"{ARTIFACT} artifact and give its path instead.")


def host_of(link: str) -> str:
    """The host a link would download from. Raises ValueError for one it cannot read."""
    _provider_for(link)
    return urlsplit(link).hostname or ""


def _safe_path(name: str) -> PurePosixPath | None:
    """Only `tessella.sqlite` and `screenshots/<case>/<image>`, wherever the artifact nests
    them. Nothing else in an archive is written, and nothing can land outside `folder`."""
    parts = PurePosixPath(name.replace("\\", "/")).parts
    if ".." in parts:
        return None
    if parts and parts[-1] == DATABASE:
        return PurePosixPath(DATABASE)
    if "screenshots" in parts:
        tail = parts[parts.index("screenshots"):]
        if len(tail) == 3:
            return PurePosixPath(*tail)
    return None


def _save_files(files, folder: Path) -> bool:
    """Write the files under `folder`, skipping unsafe paths. True if the database was among
    them."""
    found = False
    for name, data in files:
        target = _safe_path(name)
        if target is None:
            continue
        path = folder / target
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        found = found or str(target) == DATABASE
    return found


def _unzip(data: bytes):
    """The (name, bytes) of each safe file in a zip."""
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        for info in archive.infolist():
            if not info.is_dir() and _safe_path(info.filename) is not None:
                yield info.filename, archive.read(info)


def _from_disk(path: Path, folder: Path) -> bool:
    """Copy a run already on disk (a folder, a zip, or the database itself) into `folder`. True
    if the database was found."""
    if path.is_dir():
        return _save_files(((str(f.relative_to(path)), f.read_bytes()) for f in path.rglob("*") if f.is_file()), folder)
    if zipfile.is_zipfile(path):
        return _save_files(_unzip(path.read_bytes()), folder)
    return _save_files([(DATABASE, path.read_bytes())], folder)


def _check_link(link: str, allow: list[str]) -> None:
    """Refuse a run link that is not https, or whose host is neither a known CI service nor in
    network.allow (`allow`): the link decides where a CI token is sent."""
    parts = urlsplit(link)
    host = parts.hostname or ""
    if parts.scheme != "https":
        raise ValueError(f"only https run links are downloaded, not {parts.scheme}://")
    if host not in _KNOWN_HOSTS and not host.endswith(".visualstudio.com") and not net.is_allowed(link, allow):
        raise net.EgressBlocked(f"{host} is not a known CI service: add it to network.allow to download from it")


def fetch(source: str, folder: Path, allow: list[str] = ()) -> None:
    """Put the run's database and screenshots in `folder`. `allow` (network.allow) names the
    self-hosted CI servers a link may point at. Raises with a plain reason."""
    path = Path(source)
    if "://" not in source:
        if not path.exists():
            raise FileNotFoundError(f"no such file: {source}")
        found = _from_disk(path, folder)
    else:
        provider, link_parts = _provider_for(source)
        _check_link(source, list(allow))
        got = provider(source, link_parts)
        files = got if got and isinstance(got[0], tuple) else [f for blob in got for f in _unzip(blob)]
        found = _save_files(files, folder)
    if not found:
        raise FileNotFoundError(f"no {DATABASE} in that {'artifact' if '://' in source else 'path'}")
    if not (folder / DATABASE).read_bytes().startswith(b"SQLite format 3"):
        raise ValueError(f"{DATABASE} in that artifact is not a database")

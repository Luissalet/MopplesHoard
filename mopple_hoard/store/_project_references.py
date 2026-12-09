"""Save references in family projects through their existing tools."""

from urllib.parse import quote

from ..hoard_link import family
from ._records import reference


class ProjectServiceError(RuntimeError):
    """The project service could not complete the request."""


def _atlas(tool, arguments):
    reply = family.call("atlas", tool, arguments, timeout=8)
    result = reply.get("result")
    if not reply.get("ok") or not isinstance(result, dict) or result.get("ok") is False:
        raise ProjectServiceError("The project service could not complete the request.")
    return result


def reference_projects():
    result = _atlas("atlas_projects", {"state": "active"})
    return {
        "projects": [{"id": item["id"], "name": item["name"]} for item in result.get("projects", [])],
    }


def send_reference(store, *, uri, project_id, scope=None, locator=None):
    uri = reference(uri).uri
    item = store.get_item(uri, scope=scope)
    if item is None:
        return None
    address = f"{uri}#{quote(locator, safe='')}" if locator else uri
    result = _atlas("atlas_family_reference_save", {"project_id": project_id, "uri": address, "title": item["title"]})
    saved = result.get("reference")
    if not isinstance(saved, dict) or saved.get("uri") != uri or (saved.get("locator") or None) != (locator or None):
        raise ProjectServiceError("The project service did not return the saved reference.")
    return {"project_uri": f"hoard://atlas/project/{quote(project_id, safe='')}", "reference": saved}

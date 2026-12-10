"""Save references in family projects through their existing tools."""

from urllib.parse import quote

from ..hoard_link import family
from ._reading_lists import reading_lists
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

    return {"project_uri": _project_uri(project_id),
            "reference": _send(uri, item["title"], locator, project_id)}


def _project_uri(project_id):
    return f"hoard://atlas/project/{quote(project_id, safe='')}"


def _send(uri, title, locator, project_id):
    address = f"{uri}#{quote(locator, safe='')}" if locator else uri
    result = _atlas("atlas_family_reference_save", {"project_id": project_id, "uri": address, "title": title})
    saved = result.get("reference")
    if not isinstance(saved, dict) or saved.get("uri") != uri or (saved.get("locator") or None) != (locator or None):
        raise ProjectServiceError("The project service did not return the saved reference.")

    return saved


def send_reading_list(store, *, list_id, project_id, entry_ids=None):
    reading_list = reading_lists(store, action="get", id=list_id)["list"]
    if reading_list is None:
        return None
    requested = set(entry_ids) if entry_ids is not None else None
    addresses = {}
    for entry in reading_list["entries"]:
        if requested is None or entry["id"] in requested:
            addresses.setdefault((entry["uri"], entry["locator"]), entry)
    sent, pending = [], []
    for (uri, locator), entry in addresses.items():
        try:
            _send(uri, entry["title"], locator, project_id)
        except ProjectServiceError:
            pending.append(entry)
        else:
            sent.append(entry)
    return {"project_uri": _project_uri(project_id), "sent": sent, "pending": pending}

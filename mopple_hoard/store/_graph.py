"""Scope-aware lookups and traversal for item references."""

from ._records import SCOPE_SQL, VALID_SQL, record, reference, row_scope


def raw_item(conn, uri):
    return conn.execute("SELECT * FROM items WHERE uri = ?", (uri,)).fetchone()


def is_visible(row, scope, valid, *, include_silenced=False):
    return (
        row_scope(row) == scope and (include_silenced or row["silenced_at"] is None)
        and row["valid_from"] <= valid and (row["valid_to"] is None or valid < row["valid_to"])
    )


class Neighborhood:
    def __init__(self, conn, scope, valid):
        self.conn = conn
        self.scope = scope
        self.valid = valid
        self.nodes = {}

    def node(self, uri, label=""):
        if uri not in self.nodes:
            item = raw_item(self.conn, uri)
            if item is None:
                ref = reference(uri)
                node = {"uri": uri, "kind": ref.kind, "title": label or uri, "external": True}
            elif is_visible(item, self.scope, self.valid):
                node = record(self.conn, item, ("meta",))
            else:
                node = None
            self.nodes[uri] = node
        node = self.nodes[uri]
        if node is not None and label and node.get("external") and node["title"] == uri:
            node["title"] = label
        return node

    def links(self, uri):
        for edge in self.conn.execute(f"""
            SELECT * FROM edges WHERE (from_uri = ? OR to_uri = ?) AND {SCOPE_SQL} AND {VALID_SQL}
            ORDER BY from_uri, to_uri, rel
        """, (uri, uri, *self.scope, self.valid, self.valid)):
            if edge["from_uri"] == uri:
                other, label = edge["to_uri"], edge["to_label"]
                self.node(uri, edge["from_label"])
            else:
                other, label = edge["from_uri"], edge["from_label"]
                self.node(uri, edge["to_label"])
            if self.node(other, label) is not None:
                yield other, edge

    def around(self, uri, depth):
        seed = self.node(uri)
        if seed is None:
            return {"nodes": [], "edges": []}
        nodes = {uri: seed}
        edges = {}
        frontier = [uri]
        for _ in range(depth):
            following = []
            for root in frontier:
                for other, edge in self.links(root):
                    if edge["uri"] not in edges:
                        edges[edge["uri"]] = record(self.conn, edge)
                    if other not in nodes:
                        nodes[other] = self.nodes[other]
                        following.append(other)
            if not following:
                break
            frontier = following
        if seed.get("external") and not edges and not next(self.links(uri), None):
            return {"nodes": [], "edges": []}
        return {"nodes": list(nodes.values()), "edges": list(edges.values())}

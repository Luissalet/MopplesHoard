# Mopple y Faustus

Mopple expone su memoria central por la API de almacenamiento y el catálogo MCP. Faustus puede buscar con `mopple_recall`, leer fichas con `mopple_get` y publicar con `mopple_remember` y `mopple_ingest`.

## Enlaces entre revisiones

`mopple_link_revision` recibe un ámbito, un `request_id`, un origen y un resultado con `uri`, `revision` y un `locator` opcional. Admite `derived_from`, `cites` y `supersedes`. Un reintento con la misma operación conserva la arista. `mopple_derivatives` consulta sus relaciones entrantes o salientes y pagina por cursor. Las rutas HTTP equivalentes son `POST /api/store/link_revision` y `POST /api/store/derivatives`.

La ficha muestra y permite registrar estas relaciones. Los enlaces conservan la revisión y el localizador. El contenido archivado de una revisión depende de la aplicación que la produjo.

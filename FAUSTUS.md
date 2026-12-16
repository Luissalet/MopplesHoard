# Mopple y Faustus

En **Ontología → Uniones**, `GET /api/ontology/joins` y `mopple_ontology` con `action="joins"`, cada relación incluye `evidence` con fecha de comprobación, muestra agregada y destinos alternativos. Antes de generar una consulta, Mopple aparta las sugerencias con una única clave coincidente, coincidencias parciales, destinos ambiguos o multiplicación de filas. Quedan disponibles para revisión. Una ratificación se conserva al volver a compilar.

Mopple expone su memoria central por la API de almacenamiento y el catálogo MCP. Faustus puede buscar con `mopple_recall`, leer fichas con `mopple_get` y publicar con `mopple_remember` y `mopple_ingest`. La Biblioteca puede guardar una nota en el mismo almacén mediante `POST /api/store/put_item`; la ficha abre su dirección de origen cuando lleva una referencia de familia.

## Enlaces entre revisiones

`mopple_link_revision` recibe un ámbito, un `request_id`, un origen y un resultado con `uri`, `revision` y un `locator` opcional. Admite `derived_from`, `cites` y `supersedes`. Un reintento con la misma operación conserva la arista. `mopple_derivatives` consulta sus relaciones entrantes o salientes y pagina por cursor. Las rutas HTTP equivalentes son `POST /api/store/link_revision` y `POST /api/store/derivatives`.

La ficha muestra y permite registrar estas relaciones. Los enlaces conservan la revisión y el localizador. El contenido archivado de una revisión depende de la aplicación que la produjo.

## Ejemplos de procedimientos

`mopple_record_procedure_example` registra una ejecución con objetivo, tipo de resultado, tres referencias (`procedure`, `run`, `output`), ámbito y las comprobaciones comunicadas por quien ejecutó el procedimiento. Cada comprobación contiene `key`, `field`, `op`, `expected` y `passed`. `mopple_procedure_examples` recupera ejecuciones que traen al menos una comprobación y todas la han superado. Las rutas HTTP equivalentes son `POST /api/store/record_procedure_example` y `POST /api/store/procedure_examples`. La pestaña «Ejemplos de ejecución» de Skills permite buscarlas y abrir sus referencias.

## Estado de las referencias

`mopple_ref_status` y `POST /api/store/ref_status` consultan en lote direcciones, localizadores y revisiones en un ámbito. Cada posición conserva la referencia pedida e indica si está presente, si una revisión registrada en el linaje ha sido sustituida o si falta. Devuelve también la revisión actual del elemento cuando está disponible y el localizador si sigue existiendo. La ficha admite `revision` y `locator` en la dirección.

## Relacionado en la familia

`mopple_related` y `POST /api/store/related` reciben la dirección de un elemento y su ámbito. Devuelven primero enlaces registrados hacia objetos de otras aplicaciones y completan con coincidencias de texto en ese mismo ámbito. La ficha muestra el motivo del resultado y permite abrir la ficha de memoria o el destino original.

## Guardar una referencia en un proyecto

`mopple_reference_projects` y `GET /api/store/reference_projects` muestran los proyectos activos que Atlas ofrece a Mopple. `mopple_send_reference` y `POST /api/store/send_reference` guardan la dirección, el título y el localizador de un elemento en el proyecto elegido. El destino devuelve la referencia guardada y la dirección que abre el proyecto. El archivo o documento de origen sigue en su aplicación.

## Búsquedas guardadas

`mopple_saved_searches` y `POST /api/store/saved_searches` permiten listar (`list`), guardar (`save` con `name` y `search`) y quitar (`remove` con `id`) consultas de la Biblioteca. `search` conserva los argumentos de recall y puede reutilizarse con `mopple_recall`. El mismo nombre y los mismos argumentos conservan la misma entrada. La Biblioteca guarda los parámetros de la búsqueda actual en su dirección.

## Notas con cita

Una ficha o un pasaje puede convertirse en una nota editable desde «Guardar como nota». Su campo `source` contiene `kind: "citation"`, `uri`, `locator`, `revision` y `scope` de la fuente. `mopple_remember` y `POST /api/store/put_item` aceptan la misma forma para notas enviadas desde otras aplicaciones. La ficha de la nota enlaza a la cita en la memoria y al destino nativo cuando existe.

## Recuento de documentos

En búsquedas paginadas de documentos, `mopple_recall` y `POST /api/store/recall` devuelven `total_text` y `total_similar` como parte del total. El segundo grupo contiene las incorporaciones por significado o relación sin coincidencia textual.

## Listas de lectura

`mopple_reading_lists` y `POST /api/store/reading_lists` permiten listar (`list`), leer (`get`), crear (`create`), añadir una referencia (`add`), importar varias de una vez (`import` con `entries` y el `id` de la lista o un `name`), quitarla (`remove`) y eliminar la lista (`delete`). Cada entrada conserva su dirección, título, localizador, revisión y ámbito de origen. Se puede añadir desde la ficha o desde otra aplicación. La dirección `hoard://mopple/reading-list/{id}` abre la lista. La caja de búsqueda de la Biblioteca abre estas direcciones y las de elementos o pasajes con localizador tras `#`. La interfaz permite copiar un bloque JSON con `name` y `entries` e importarlo en una lista nueva o existente.

La acción `evidence` con `id` devuelve `pack` para `wh_import_evidence` y `skipped` con el motivo de cada omisión. «Copiar pasajes para Writer» copia solo el paquete. Cada fuente conserva su URI y revisión, y cada cita literal indica su localizador cuando lo hay. Se resuelve la revisión actual si la entrada no fijó una. Las referencias sin ámbito usan el ámbito personal predeterminado. Una revisión o un pasaje que ya no están disponibles se omiten. En documentos con varios pasajes hay que indicar cuál citar. El paquete admite hasta 200 fuentes y 1000 citas. Las citas de más de 50 000 unidades UTF-16, las direcciones de más de 2048 y los localizadores de más de 2000 se omiten sin recortarlos.

`mopple_send_reading_list` y `POST /api/store/send_reading_list` envían las referencias de una lista a un proyecto con `list_id` y `project_id`. La respuesta devuelve las referencias enviadas y pendientes. `entry_ids` permite reintentar solo las pendientes. El proyecto guarda la dirección y el localizador. Las revisiones se conservan en la lista de origen.

## Vista previa

`mopple_preview` y `POST /api/store/preview` devuelven un extracto indexado por dirección, ámbito y localizador. La respuesta incluye su revisión e indica si el fragmento solicitado está ausente o si el texto se ha recortado. La Biblioteca usa este extracto para consultar una fuente, añadirla a una lista o abrir la ficha exacta.

## Qué hay que actualizar cuando cambia una fuente

`mopple_impact` y `POST /api/store/impact` reciben en `uri` una dirección `hoard://`, la ruta o el nombre de un archivo, o un título, y devuelven los trabajos hechos a partir de él en todos los proyectos. Si el nombre es dudoso, devuelven `candidates`. La cadena se sigue por los enlaces entre revisiones, los enlaces de procedencia (`derived_from`, `digest_of`, `uses_dataset`, `source_of`…), la fuente que declara cada elemento y las listas de lectura. `projects` agrupa los trabajos por proyecto. Cada trabajo trae su estado, la fuente por la que entra (`via`), la revisión que usó y la actual, `memory_url` y `open_url`.

Estados: `update` (usó una revisión anterior), `after` (antes hay que actualizar algo de lo que parte), `check` (la fuente cambió después y no consta qué revisión usó), `unknown`, `current` y `replaced`. `source.versions` enumera las revisiones conocidas y señala las sustituidas. `revision` limita la respuesta a los trabajos que usaron esa revisión, `assume_changed` supone que la fuente cambia ahora y `only_pending` deja lo pendiente. Sin `uri`, la herramienta enumera las fuentes que han cambiado después de usarse (`GET /api/store/impact/stale`). `mopple_mark_updated` y `POST /api/store/impact/updated` anotan que un trabajo ya sigue la revisión actual de su fuente. La pantalla «Impacto» ofrece lo mismo y se abre también desde cada ficha.

## Memoria lenta o parada

`GET /api/store/pulse` responde al momento, sin leer la base, aunque haya una búsqueda en curso. `state` vale `ready`, `warming` (leyendo el modelo y los vectores al arrancar), `slow` o `failing`, y `running` indica qué búsquedas siguen en marcha y cuánto llevan. Si no responde, la aplicación está parada. `/api/health` y `mopple_status` incluyen el mismo bloque en `memory`, y cada recall trae `pace` con sus milisegundos.

## Impacto entre revisiones

`mopple_revision_impact` y `POST /api/store/revision_impact` siguen las relaciones registradas desde una revisión en su ámbito. Enumeran sus dependientes directos e indirectos, la distancia más corta y el salto que lleva a cada referencia. La ficha abre las revisiones y localizadores que participaron en la cadena.

`family_delivery_get` (13-12-2026, #5061) devuelve el recibo de un `mopple_link_revision` o `mopple_record_procedure_example` anterior por su `request_id`: `status: done` con la misma respuesta que dio la llamada, o `status: missing` si no se escribió. Un encargo reanudable del Hub cortado tras la escritura lo pregunta antes de reenviar y no duplica. Prueba: `tests/tools/test_family_delivery.py`.

`mopple_recall_quality` (13-12-2026, #5068) lanza el banco de calidad del recuerdo (56 recuerdos, 36 preguntas y 10 frases repartidos por esferas) contra el recall real en un almacén temporal aparte. Mide aciertos, MRR, fugas entre esferas, caducados y latencia en cuatro modos (híbrido, palabras, significado y frase), guarda cada pasada y compara dos. Pantalla «Calidad del recuerdo».

`mopple_skill_draft` (13-12-2026, #5070 y #5073) crea un borrador de skill a partir de una fuente ya guardada (resumen de vídeo, documento de biblioteca, enlace o nota) o de apuntes en PDF, EPUB, DOCX o Markdown. El modelo local lo redacta y solo se aceptan citas a pasajes leídos; el borrador se revisa en Skills → Borradores y se publica en el banco enlazado a su fuente. Si la fuente cambia, se detecta y se puede reescribir.

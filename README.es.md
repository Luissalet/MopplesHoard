# Mopple's Hoard

[English](README.md)

Mopple es el servicio local de memoria y conocimiento de la familia Hoard. Cada instancia expone mediante FastAPI los módulos disponibles en su instalación e indica su estado en `GET /api/health`. Sirve la interfaz web desde `mopple_hoard/static/` cuando está compilada.

## Qué contiene

- **Biblioteca**: una búsqueda sobre ítems, documentos y hechos guardados, por texto, ámbito, tipo, app de origen y fecha. Lista documentos o pasajes: un pasaje enseña el texto citado, dónde está en su documento (página, párrafo, líneas...) y los otros documentos que tienen el mismo texto. Coincidencia con cualquier palabra, con todas, solo con el texto, frase exacta o dentro de palabra (con «empezar por» y «contar el título» donde valen), orden por relevancia o por fecha (de validez o de registro), y paginación de la lista entera con su total exacto. Una línea bajo la caja dice qué palabras se buscaron y cuáles se descartaron, cada app de la página enseña su último dato y su última importación (con aviso si son viejos o la importación falló), unos «filtros avanzados» plegados admiten metadatos (`clave=valor`) y prefijos de localizador, y la pantalla sigue la construcción del índice para buscar dentro de palabra y lanza la búsqueda cuando está listo.
- **Skills**: un banco de procedimientos para agentes recogidos de carpetas y repositorios públicos, etiquetados por ámbito, tipo de trabajo, tecnología, resultado y app. Recomienda skills para una necesidad descrita con el motivo de cada una, registra cómo funcionaron, lista las necesidades que nada cubrió sigue leyendo sus fuentes y buscando otras nuevas en segundo plano, y muestra para cada app de la familia las skills que lleva y las que podría añadir. Ver [el banco de skills](docs/SKILLBANK.md).
- **Ontología**: términos de negocio sobre las bases que declaran las apps, las tablas y columnas donde vive cada uno, uniones confirmadas contra los datos y SQL validado antes de ejecutarse en solo lectura (una consulta puede unir dos apps). Una persona ratifica lo que es fiable. Ver [la ontología](docs/ONTOLOGY.md).
- **Orden del recall**: un resultado encontrado solo por significado tiene que estar cerca para quedarse, la valoración de un ítem (`mopple_feedback`) lo sube o lo baja en búsquedas posteriores y la antigüedad lo baja un poco.
- **Ventanas grandes de recall**: `limit` 50 o 100 responde en unas décimas de segundo sobre un almacén de 95.000 ítems (antes tardaba de 1 a 2 s), con los mismos resultados en el mismo orden; `python -m mopple_hoard.store.bench` lo mide sobre una copia del almacén. Ver [el contrato del almacén](docs/STORE.md#large-recall-windows).
- **Recall por pasajes**: `mopple_recall` (y `POST /api/store/recall`) con `granularity: "passage"` ordena los fragmentos en lugar de los documentos, como mucho `per_document` (2 por defecto) de cada documento; el mismo pasaje presente en varios documentos sale una vez y nombra los demás en `also_in`. El modo por defecto, `"document"`, no cambia.
- **Recall de buscador**: la misma tool y la misma ruta aceptan `match` (`any`, `all`: todas las palabras con contenido, `text`: alguna; con `all` y `text` el significado solo reordena), `order` (`relevance` o `recent`) y `offset`, y entonces responden `total` y `has_more` para que una app pagine su propia búsqueda (ver `docs/STORE.md`). Sin ellas la respuesta no cambia.
- **Opciones de búsqueda**: el recall paginado acepta también `match: "phrase"` (palabras seguidas y en orden, sin quitar las vacías), `match: "substring"` (dentro de palabras, con un índice de trigramas que se construye la primera vez que se pide), `prefix`, `with_title`, filtros `meta`, `locator_prefix`/`locator_prefix_not`, `order_by` (`valid_from`, `recorded_from`, `meta.<clave>`), `limit: 0` para contar y páginas de hasta 500; la respuesta añade `terms` (palabras usadas y descartadas) y `freshness` (último ítem y última importación de cada app). Ver `docs/STORE.md`.
- **Novedades y páginas de elemento**: «Novedades» lista lo último que ha registrado la memoria, sin consulta, por día, aplicación o tipo, con filtros de periodo, aplicaciones, tipos, ámbito y registros operativos (ocultos por defecto); cada resultado abre la página de su elemento (`/item?uri=…`, también para cualquier URI `hoard://` que guarde la memoria): título, aplicación, tipo, ámbito, fechas, metadatos, texto y fragmentos (con `&locator=` la página salta a ese fragmento), enlaces entrantes y salientes, «Abrir en su aplicación» (donde el Hub dice que lo muestra la aplicación dueña) y «Copiar URI». Los resultados de la Biblioteca enlazan a esa página y dicen su antigüedad. Mopple declara la página en `x-family.open` para sus propias URI.
- **Novedades, fichas y fechas para la familia**: `mopple_recent` (y `/api/store/recent`) lista lo registrado desde una fecha o un plazo (`7d`), un ámbito cada vez, en plano o agrupado, con recuentos por aplicación, tipo y día y la frescura de cada aplicación; `mopple_get` (y `/api/store/get_many`) lee la ficha breve de hasta 100 URI a la vez; las respuestas de recall traen `valid_from` y `recorded_from` (las paginadas siempre, las clásicas con `dates: true`), admiten varias `source_app` a la vez, `facets` (recuentos exactos por aplicación y tipo de todo el resultado) y `matched_terms` (las palabras que casó cada resultado, para resaltar). Ver [el contrato del almacén](docs/STORE.md#recent-what-was-recorded-last-without-a-query).
- **Vectores a posteriori**: lo que se importó sin modelo, o con otro modelo, recibe su vector en segundo plano mientras la app está en marcha; `GET /api/store/vectors` enseña la cobertura por modelo. Una instancia puede fijar en `data/embed-model` el modelo que midió para su propio corpus.
- **Importaciones al día**: la copia importada de cada app se vuelve a importar con una programación, desde una instantánea, según el plan `data/refresh-sources.json` (se apaga con `MOPPLE_SOURCES_REFRESH=0`); `GET /api/refresh`, `POST /api/refresh/run` y la herramienta `mopple_sources_refresh` lo muestran y lo lanzan; véase `docs/REFRESH.md`.
- **Cerebro**: una bóveda markdown con notas, wikilinks, bases, lienzo y preguntas al grafo de conocimiento.
- **Entidades** y **Revisión**: personas, proyectos y cosas con hechos fechados, y los hechos pendientes de confirmar.
- **Fuentes**: el refresco periódico de las fuentes importadas (última ejecución, resultado, duración, altas / cambios / bajas, próxima ejecución, y un botón «Refrescar ahora» por fuente con confirmación y estado en vivo), cuánto del almacén tiene vector para la búsqueda por significado y qué hace el rellenador en segundo plano, y qué módulos de esta instancia están cargados.

## Arranque local

Usa Python 3.11 o posterior. En Windows, ejecuta `Start.cmd` desde el repositorio. Prepara el entorno `.venv` y sirve la aplicación en `http://127.0.0.1:5255`.

Para ejecutarla desde un entorno de Python, instala y arranca desde la raíz del repositorio.

```sh
python -m pip install -r requirements.txt
python -m mopple_hoard --no-browser
```

La búsqueda por significado usa un modelo de embeddings: `Start.cmd` instala uno multilingüe pequeño que corre en el procesador (`pip install fastembed` en otros casos), o define `MOPPLE_EMBED_URL` y `MOPPLE_EMBED_MODEL` para usar un endpoint compatible con OpenAI. Sin ninguno, la búsqueda funciona por palabras y etiquetas.

El directorio de datos predeterminado es `data/`. Define `MOPPLE_DATA_DIR` y `MOPPLE_PORT` para arrancar otra instancia, o indica `--data-dir` y `--port` en la línea de comandos.

## Conexión de agentes

Clientes como Faustus pueden usar la definición MCP por stdio de `faustus-plugin.json`. Configura `python mcp_server.py` como comando stdio desde el mismo entorno de Python. Arranca la instancia de Mopple antes de conectar. Define `MOPPLE_URL` si usas una dirección personalizada y `MOPPLE_DATA_DIR` o `MOPPLE_TOKEN_FILE` para localizar el token de esa instancia.

`GET /api/agent/tools` enumera las herramientas disponibles. `POST /api/agent/call` recibe el `name` y los `arguments` de la herramienta con el token Bearer que se guarda en `<directorio-de-datos>/mcp-token`. El puente usa esa misma API. La herramienta `mopple_status` devuelve el estado del servicio y de los módulos. Un agente que necesita un procedimiento pregunta a `mopple_skills_recommend` con el trabajo que tiene que hacer, lee la que elige con `mopple_skill_read` e informa del resultado con `mopple_skill_feedback`.

## Comprobar la interfaz

La interfaz vive en `client/` (React, se compila en `mopple_hoard/static/` con `npm run build`). `npm test` ejecuta sus pruebas unitarias. `node e2e/headless.mjs` recorre todas las pantallas sin ventana contra un servidor de prueba; `node e2e/library-sources-live.mjs <url> <carpeta> <consulta> <consulta-de-pasaje> <fuente>` recorre Biblioteca y Fuentes de una instancia en marcha (búsquedas, cada selector, paginación, `also_in`, el panel de refresco y «Refrescar ahora», español, 390 px de ancho, las demás pantallas) y guarda capturas; `node e2e/library-options-live.mjs <url> <carpeta>` recorre las opciones de búsqueda de la Biblioteca (frase, dentro de palabra con la construcción del índice, empezar por, título, recientes por fecha, filtros de metadatos y de localizador, palabras usadas, frescura, teclado, español, 390 px) en una instancia cuyo índice para buscar dentro de palabra aún no está construido. `node e2e/item-recent-live.mjs <url> <carpeta>` recorre la página de elemento (dirección directa, salto a un fragmento, «Abrir en su aplicación», «Copiar URI», enlaces, otro ámbito), Novedades (por día, registros operativos, periodo, por aplicación, una ficha de aplicación, castellano, 390 px) y las fechas de la Biblioteca. Lánzalos contra una instancia de prueba con datos inventados (`MOPPLE_DATA_DIR` y `MOPPLE_PORT`), porque el primero arranca un refresco y el segundo construye un índice; cada uno se salta solo si no hay navegador sin ventana instalado.

## Estructura y licencia

`mopple_hoard/` contiene la aplicación HTTP, los ajustes de instancia y la copia de Hoard Link. `mcp_server.py` es el punto de entrada por stdio. Las [notas de arquitectura](docs/BUILD.md) describen los módulos y sus interfaces.

[Licencia MIT](LICENSE).

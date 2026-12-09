# Mopple's Hoard

[English](README.md)

Mopple es el servicio local de memoria y conocimiento de la familia Hoard. Cada instancia expone mediante FastAPI los módulos disponibles en su instalación e indica su estado en `GET /api/health`. Sirve la interfaz web desde `mopple_hoard/static/` cuando está compilada.

## Qué contiene

- **Biblioteca**: una búsqueda sobre ítems, documentos y hechos guardados, por texto, ámbito y fecha.
- **Skills**: un banco de procedimientos para agentes recogidos de carpetas y repositorios públicos, etiquetados por ámbito, tipo de trabajo, tecnología, resultado y app. Recomienda skills para una necesidad descrita con el motivo de cada una, registra cómo funcionaron, lista las necesidades que nada cubrió sigue leyendo sus fuentes y buscando otras nuevas en segundo plano, y muestra para cada app de la familia las skills que lleva y las que podría añadir. Ver [el banco de skills](docs/SKILLBANK.md).
- **Ontología**: términos de negocio sobre las bases que declaran las apps, las tablas y columnas donde vive cada uno, uniones confirmadas contra los datos y SQL validado antes de ejecutarse en solo lectura (una consulta puede unir dos apps). Una persona ratifica lo que es fiable. Ver [la ontología](docs/ONTOLOGY.md).
- **Orden del recall**: un resultado encontrado solo por significado tiene que estar cerca para quedarse, la valoración de un ítem (`mopple_feedback`) lo sube o lo baja en búsquedas posteriores y la antigüedad lo baja un poco.
- **Ventanas grandes de recall**: `limit` 50 o 100 responde en unas décimas de segundo sobre un almacén de 95.000 ítems (antes tardaba de 1 a 2 s), con los mismos resultados en el mismo orden; `python -m mopple_hoard.store.bench` lo mide sobre una copia del almacén. Ver [el contrato del almacén](docs/STORE.md#large-recall-windows).
- **Recall por pasajes**: `mopple_recall` (y `POST /api/store/recall`) con `granularity: "passage"` ordena los fragmentos en lugar de los documentos, como mucho `per_document` (2 por defecto) de cada documento; el mismo pasaje presente en varios documentos sale una vez y nombra los demás en `also_in`. El modo por defecto, `"document"`, no cambia.
- **Recall de buscador**: la misma tool y la misma ruta aceptan `match` (`any`, `all`: todas las palabras con contenido, `text`: alguna; con `all` y `text` el significado solo reordena), `order` (`relevance` o `recent`) y `offset`, y entonces responden `total` y `has_more` para que una app pagine su propia búsqueda (ver `docs/STORE.md`). Sin ellas la respuesta no cambia.
- **Vectores a posteriori**: lo que se importó sin modelo, o con otro modelo, recibe su vector en segundo plano mientras la app está en marcha; `GET /api/store/vectors` enseña la cobertura por modelo. Una instancia puede fijar en `data/embed-model` el modelo que midió para su propio corpus.
- **Importaciones al día**: la copia importada de cada app se vuelve a importar con una programación, desde una instantánea, según el plan `data/refresh-sources.json` (se apaga con `MOPPLE_SOURCES_REFRESH=0`); `GET /api/refresh`, `POST /api/refresh/run` y la herramienta `mopple_sources_refresh` lo muestran y lo lanzan; véase `docs/REFRESH.md`.
- **Cerebro**: una bóveda markdown con notas, wikilinks, bases, lienzo y preguntas al grafo de conocimiento.
- **Entidades** y **Revisión**: personas, proyectos y cosas con hechos fechados, y los hechos pendientes de confirmar.
- **Fuentes**: qué módulos de esta instancia están cargados.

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

## Estructura y licencia

`mopple_hoard/` contiene la aplicación HTTP, los ajustes de instancia y la copia de Hoard Link. `mcp_server.py` es el punto de entrada por stdio. Las [notas de arquitectura](docs/BUILD.md) describen los módulos y sus interfaces.

[Licencia MIT](LICENSE).

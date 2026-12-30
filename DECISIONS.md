# Decisiones de diseño

Cada entrada recoge una decisión, su razón y, cuando las hubo, las alternativas
descartadas. El formato es un ADR ligero (Architecture Decision Record).

---

## 1. Nombre: `husk`

*Husk* es "cáscara": la capa fina que va alrededor del modelo. El LLM pone la
capacidad y `husk` la estructura que lo convierte en un agente. El nombre es
corto, se puede importar (`import husk`) y no está atado a ningún dominio, porque
la especialización vive en paquetes de plugins y no en el núcleo.

## 2. Layout `src/`

El código vive en `src/husk/`. Así los tests no pueden importar por error el
código del directorio: para importar `husk` hay que instalarlo
(`pip install -e .`), igual que hará un usuario real.

## 3. Límite de tamaño comprobado en CI

`tests/test_loc_budget.py` falla si el núcleo supera **800 SLOC** o
**3 dependencias** de runtime. Ahora mismo tiene **772 SLOC y 1 dependencia**
(httpx). Que el núcleo sea pequeño es la idea central del proyecto, y si solo se
dice en el README, con el tiempo se deja de cumplir.

Se cuentan las líneas que no están vacías ni son comentarios, y los docstrings
también, que es el criterio más estricto. Las dependencias de *build* (hatchling)
y de *dev* (pytest) no cuentan.

## 4. Una sola dependencia de runtime: `httpx`

httpx aporta timeouts y un cliente HTTP sólido. Docker se controla por su CLI
(subprocess) y no con la librería `docker` de Python, que arrastra mucho para lo
que ya hacen `docker run` y `docker exec`. Cada dependencia añade peso y
superficie de ataque, y es otra cosa que se puede romper.

También se descartó el SDK oficial de OpenAI, que ataría el proyecto a un
proveedor y a su ritmo de releases. `/chat/completions` es un estándar de facto y
se habla a mano en ~50 líneas.

## 5. Bucle ReAct propio (`core/loop.py`)

Se envía la conversación al modelo. Si pide herramientas, se ejecutan y se le
devuelven las observaciones; si no, esa es la respuesta final. Un agente no es
mucho más que un prompt, un bucle, una ventana de contexto y un parser de
acciones, y el bucle tiene que poder leerse de un vistazo (~100 SLOC). Frameworks
como LangChain lo esconden tras capas de abstracción que aquí no hacen falta.

`_dispatch` nunca lanza excepciones. Si una herramienta falla, o el modelo emite
una llamada mal formada (sin `id`, sin nombre, JSON inválido), el error se
convierte en una observación de texto para que el modelo lo corrija.

## 6. Última respuesta al llegar a un límite

Al agotar el límite de pasos o el timeout, o ante un error del proveedor (429,
5xx, red), no se lanza una excepción: se pide al modelo una última respuesta con
lo que tenga, sin más herramientas. Un agente choca con estos límites
constantemente, y una respuesta parcial es mucho más útil que un stack trace.

## 7. Sandbox de dos niveles (`sandbox/container.py`)

- Tier 1: contenedor Docker efímero y endurecido. Sin red, usuario no-root,
  `--cap-drop ALL`, `no-new-privileges`, rootfs de solo lectura con tmpfs en
  `/work` y `/tmp`, límites de CPU/memoria/PIDs y `--rm`. El timeout se aplica
  dentro del contenedor (`timeout -s KILL`), así que un comando colgado muere de
  verdad y no solo su cliente.
- Tier 0: subprocess en un directorio temporal del host, con un aviso de que
  **no hay aislamiento**. Prefiere un shell POSIX; si solo hay `cmd.exe`, se le
  indica al modelo en el prompt de sistema (`shell_hint`). Cada comando se
  escribe a un script temporal y se ejecuta el fichero, lo que evita los
  problemas de comillas de Windows (`list2cmdline`).

El tier 0 existe para poder desarrollar y testear en una máquina sin Docker, y no
es apto para comandos no confiables. `auto` comprueba que el demonio de Docker
responde (`docker info`), no solo que exista el binario.

## 8. Deny-list genérica y revisor humano (`core/safety.py`)

La deny-list solo bloquea acciones peligrosas para el host, sea cual sea la tarea
(`rm -rf /`, `mkfs`, fork bomb, `shutdown`…). El núcleo no sabe de dominios, así
que una política más específica tiene que ir en un plugin. La deny-list es un
filtro barato y no sirve como frontera de seguridad: la frontera es el sandbox.

El revisor es `Safety.hitl`, un `callable(prompt) -> bool`. Por defecto no hay
ninguno y todo lo que necesita revisión se deniega: una herramienta `risky`,
un comando fuera de la allowlist, una regla que responde `ask`. Con
`Safety(auto_approve_risky=True)` se ejecuta sin revisor una herramienta que solo
es `risky`; lo demás sigue denegado. La CLI activa esa opción cuando no se pasa
`--approve`, porque su única herramienta es el shell, y con `--approve` pone una
confirmación real. Las herramientas marcadas `risky=True` pasan siempre por ese
filtro (la de shell lo está por defecto).

## 9. Compactación de contexto al 80% (`core/context.py`)

Las ejecuciones largas desbordan la ventana. Se estiman los tokens (~4
caracteres/token) y, al llegar al 80%, se compacta: quedan el prompt de sistema,
la tarea original, un resumen del tramo intermedio (escrito por el propio LLM) y
los últimos turnos. El resumen conserva lo útil de ese tramo y reduce el coste. La
estimación es aproximada, pero basta para decidir cuándo compactar; un tokenizador
real añadiría una dependencia.

- La estimación cuenta también los `tool_calls` y las especificaciones de las
  herramientas; en un agente que usa herramientas, ahí está la mayor parte del
  contenido.
- La cola conservada nunca empieza por un mensaje `tool` huérfano: la API lo
  rechaza si no va justo detrás del `assistant` con sus `tool_calls`.
- El resumen se inserta con rol `user`, porque algunos proveedores (plantillas de
  Ollama, gateways estrictos) ignoran o rechazan un segundo `system` que no va al
  principio.

## 10. Logging en JSONL, una línea por evento (`cli.py`)

Cada evento (`run_start`, `assistant`, `tool_call`, `tool_result`, `denied`,
`provider_error`, `compact`, `degrade`, `degrade_answer`, `run_end`) es un objeto
JSON en su propia línea. Toda llamada al modelo deja evento, también el resumen de
la compactación y la respuesta degradada, con su error si falla. Las llamadas a
herramientas también, y las de argumentos inválidos salen como `tool_result` con
`kind="invalid"`.

Se eligió JSONL porque se filtra con `grep`, se compara con `diff` y se procesa en
streaming. Por defecto va a stderr y `--log fichero` lo manda a disco; nunca se
mezcla con la respuesta final (stdout).

## 11. Idioma

Código, comentarios y README van en inglés, para una audiencia open source
internacional. Este registro va en español.

## 12. Fallos corregidos tras la primera versión

Tras la primera versión se revisó el código por áreas buscando cómo romperlo
(bucle y protocolo, sandbox, multiplataforma, compactación, tests y
empaquetado). Solo se aceptaron los fallos que se podían reproducir: salieron 16, más un
17º que apareció al ejecutar en Windows real. Todos están corregidos y la mayoría
tiene test:

- Las llamadas a herramientas mal formadas y los errores del proveedor ya no
  tumban la ejecución; degradan.
- Un HTTP 200 sin `choices` (errores pasados como 200, filtros de contenido,
  respuestas vacías) da un error claro en vez de un `KeyError`.
- En el sandbox, el timeout se aplica dentro del contenedor, que ahora está
  endurecido; el fallback funciona con el demonio de Docker apagado y el setup
  tiene timeout.
- En Windows y otros sistemas: salida decodificada en UTF-8 con
  `errors="replace"`, `PYTHONUTF8=1` en los procesos hijos, stdout tolerante a
  cualquier carácter, limpieza de temporales que aguanta en Windows y ejecución
  vía script temporal.
- La estimación de contexto cuenta `tool_calls` y specs, y el resumen usa un rol
  portable.

El núcleo pasó de 488 a 609 SLOC. Casi todos los fallos estaban en los casos
límite (red, respuestas raras del proveedor, el sistema operativo real). Algunos
solo aparecen al ejecutar, así que con los tests y la revisión estática no basta.

---

## 13. Cambios de la versión 0.2.0

Tras repasar el código línea a línea por segunda vez, se amplió el núcleo sin romper
la API pública: todo son añadidos. Una
limpieza previa lo bajó de 609 a 560 SLOC, y con los cambios quedó en 751, con la
misma dependencia y 56 tests.

Bucle (`loop.py`, `tools/base.py`, `safety.py`):

- El `_dispatch` nunca lanza ante argumentos mal formados: un dict en vez de
  string, un JSON que no es objeto (`null`, `[1]`, `"x"`), o kwargs que el
  esquema no declara (se descartan y se avisa al modelo).
- Una herramienta que devuelve algo que no es string (dict/list/None) se
  codifica a JSON en vez de romper la siguiente petición; los dict/list se
  guardan además como resultado estructurado en `RunResult.records`.
- La salida de toda herramienta se trunca en un mismo sitio (`clip`,
  `Safety.max_output`), no solo la de shell.
- Los nombres de herramienta se validan (`[A-Za-z0-9_-]{1,64}`) y el constructor
  del `Agent` rechaza los duplicados.
- Se sintetiza el `id` de una llamada cuando el servidor lo omite, para que los
  turnos con varias llamadas sigan siendo válidos.

Proveedor (`providers/openai_compat.py`):

- Reintentos acotados ante errores transitorios (429/5xx, errores de red), con
  respeto a `Retry-After` y backoff; no reintenta si la cuota está agotada.
- Los errores HTTP incluyen el cuerpo. El timeout y los reintentos se configuran
  por entorno (`HUSK_TIMEOUT`, `HUSK_MAX_RETRIES`).
- Los parámetros de muestreo se pueden fijar (`HUSK_PARAMS`, p. ej.
  `temperature`, `seed`) para que un run sea repetible; nunca pueden sobrescribir
  `model`/`messages`.
- Se acumula el uso (`usage`: tokens de prompt/completion, cacheados y de
  razonamiento, llamadas, tiempo, reintentos) y queda `last_meta` por llamada.

Medición (`context.py`, `loop.py`, `cli.py`), para poder comparar cobertura, coste
y tiempo de los plugins en benchmarks públicos:

- `RunResult`: respuesta, razón de término (`final`/`step_limit`/`timeout`/
  `provider_error`), pasos, tiempo, uso de tokens, conteos (ok/error/invalid/
  denied) y resultados estructurados. `Agent.run()` sigue devolviendo el string;
  `Agent.run_result()` devuelve el objeto completo. Es reentrante (sin estado por
  run en `self`).
- Cada evento del log lleva `run_id`. `run_start` incluye la versión y un
  manifiesto con `config_sha`, que agrupa barridos de benchmark por configuración
  y no lleva secretos. `run_end` se emite en toda salida con el `RunResult`. Con
  eso un run se puede agrupar y reproducir desde su log.
- El CLI devuelve códigos de salida (`0` final, `3` degradado, `4` error de
  proveedor) para que un arnés distinga éxito de degradación.

Seguridad (`safety.py`, `sandbox/container.py`, `cli.py`):

- La política tiene precedencia fija (deny > ask > allowlist > regla-allow >
  risky > allow). Un deny es un bloqueo duro y ni el revisor humano lo aprueba;
  antes solo disparaba una aprobación que se respondía sola que sí. Los patrones
  de deny cubren raíces del host en POSIX y Windows/Git-Bash (`/`, `~`, `/c/`,
  `C:\`), sin falsos positivos en rutas normales.
- `allow` pasa a ser una restricción por "hoja" de argumento (el comando entero
  debe encajar), y las reglas de plugin (`rules`) permiten que la capa de
  dominio imponga su propia política sin tocar el núcleo.
- Si el hook HITL lanza una excepción, se deniega en vez de caerse. Sin terminal
  para aprobar (no-TTY), también se deniega.
- El subclaseo de `approve()` se sigue respetando como punto de decisión.
- El sandbox local ya no hereda las variables del host, así que la API key no
  llega a los comandos del modelo. `HOME` y los temporales quedan dentro del
  sandbox, la salida en memoria está acotada y el timeout mata el árbol de
  procesos (un proceso en segundo plano ya no sobrevive al timeout ni al cierre).
  El script del comando vive fuera del directorio visible por el agente.
- El CLI es fail-closed: sin Docker no ejecuta en el host salvo opt-in explícito
  (`--no-docker` o `--approve`); `--require-isolation` exige Docker.
- `Sandbox.describe()` y `Safety.describe()` alimentan el manifiesto (`config_sha`).

## 14. Cambios de la versión 0.3.0

Se comparó lo que afirma el README con lo que hace el código, y de ahí salieron
estos cambios (751 → 772 SLOC, misma dependencia). La versión sube a **0.3.0**
porque el valor por defecto de `Safety` cambia de comportamiento
(`CHANGELOG.md`):

- Sin revisor, lo que necesita revisión se deniega (ver #8). Una política que
  lanza una excepción cuenta como denegación y queda en el log. La deny-list
  cubre dos variantes obvias más.
- Dejan evento los argumentos inválidos, el resumen de la compactación y la
  respuesta degradada (ver #10). `Context.fit` y `ask` aceptan un `log` opcional
  para ello.
- `RunResult.steps` cuenta los turnos de modelo completados (antes valía 0 si el
  run acababa en el primero).
- El tier Docker acota la salida capturada igual que el local.

Otras cosas solo se documentaron. El límite de tiempo se comprueba entre turnos,
así que un run puede pasarse lo que duren una petición al modelo y las
herramientas de ese turno. El contenedor Docker real no tiene test automático y el
cliente del proveedor solo se prueba contra un transporte simulado. Las
herramientas de plugin se ejecutan en el proceso del host, no en el sandbox.

## Próximos pasos

- Capa de herramientas especializadas como plugins, sin tocar el núcleo
  (usa `tools=` / factorías que reciben el sandbox, `Safety.rules`, y retornos
  dict/list que sobreviven en `RunResult.records`).
- Un arnés `run_task(...)` y métricas reproducibles sobre benchmarks públicos.

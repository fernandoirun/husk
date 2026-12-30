# Decisiones de diseño

El código cita estos números en los docstrings.

## 1. Nombre: `husk`

Es «cáscara» en inglés, lo que va alrededor del modelo.

## 2. Layout `src/`

Así los tests no importan sin querer el código de la carpeta. Hay que instalarlo con
`pip install -e .`, como cualquiera que lo use.

## 3. Límite de tamaño comprobado en CI

`tests/test_loc_budget.py` falla si el núcleo pasa de 800 SLOC o de 3 dependencias de
runtime. Ahora va por 776 y una. Los docstrings cuentan, las líneas en blanco y los
comentarios no. Es un test porque un límite que solo está en el README se acaba
olvidando.

## 4. Una sola dependencia de runtime: `httpx`

A Docker se le llama por su CLI. La librería `docker` de Python arrastra mucho para lo
que hace falta aquí, que es `docker run` y `docker exec`.

El SDK de OpenAI tampoco está, porque ataría husk a un proveedor y a sus versiones. El
cliente de `/chat/completions` son unas cien líneas en `openai_compat.py`, con los
reintentos incluidos.

## 5. Bucle ReAct propio (`core/loop.py`)

Se manda la conversación al modelo. Si pide herramientas, se ejecutan y se le devuelve
lo que ha salido. Si no pide ninguna, esa es la respuesta. Para eso no me hace falta
LangChain, que lo esconde debajo de varias capas. El fichero entero son 156 SLOC, con el
log y los contadores.

Los modelos a veces llaman a una herramienta que no existe o mandan un JSON roto.
`_dispatch` no lanza una excepción en esos casos, les devuelve el error en texto y que lo
corrijan.

## 6. Última respuesta al llegar a un límite

Un agente se queda sin pasos o sin tiempo cada dos por tres, y con una excepción se
perdería lo que llevaba hecho. Se le pide una última respuesta sin herramientas. Con un
fallo del proveedor, igual.

## 7. Sandbox de dos niveles (`sandbox/container.py`)

El tier 1 es un contenedor de Docker que se borra al acabar. Va sin red, con usuario
no-root, `--cap-drop ALL`, `no-new-privileges`, el disco en solo lectura menos dos tmpfs
(`/work` y `/tmp`) y límites de CPU, memoria y PIDs. El timeout se aplica dentro del
contenedor con `timeout -s KILL`. Desde fuera solo se mata el cliente de `docker exec` y
el comando sigue corriendo.

El tier 0 es un subprocess en una carpeta temporal del host, para poder desarrollar y
pasar los tests en una máquina sin Docker. No aísla nada, y lo avisa. Cada comando se
escribe en un script y se ejecuta el fichero, porque en Windows `list2cmdline` da
problemas con las comillas. Si solo hay `cmd.exe` se le dice al modelo en el prompt, para
que no mande `ls` ni `cat`.

Para elegir se mira `docker info`. Que esté el binario no quiere decir que el demonio
esté encendido.

## 8. Deny-list genérica y revisor humano (`core/safety.py`)

La deny-list tiene cosas que se cargan el host sea cual sea la tarea: `rm -rf /`, `mkfs`,
una fork bomb, `shutdown`. Se salta escribiendo la orden de otra manera, el que aísla es
el contenedor. Las reglas de un dominio concreto las pone el plugin con `Safety.rules`.

El orden es deny, ask, allowlist, allow de una regla, `risky`, allow.

El revisor es `Safety.hitl`, una función que recibe un texto y devuelve sí o no. Si no hay
revisor se deniega todo lo que tendría que ver. `Safety(auto_approve_risky=True)` deja
pasar lo que solo es `risky`, y la CLI lo pone cuando no se usa `--approve`, porque su
única herramienta es el shell y sin eso no podría hacer nada.

## 9. Compactación de contexto al 80% (`core/context.py`)

Al llegar al 80% de la ventana se quedan el prompt de sistema, la tarea, un resumen de
lo de en medio que escribe el propio modelo y los últimos cuatro mensajes. Los tokens se
estiman a 4 caracteres cada uno, contando también los `tool_calls` y las especificaciones
de las herramientas, que en un agente son la mayor parte. Un tokenizador de verdad sería
otra dependencia.

Lo que se conserva no puede empezar por un mensaje `tool`, la API lo rechaza si no va
detrás del `assistant` que lo pidió. El resumen va con rol `user` porque hay proveedores
(plantillas de Ollama, gateways estrictos) que ignoran o rechazan un segundo `system`.

## 10. Logging en JSONL, una línea por evento (`cli.py`)

Para usar `grep` y `diff`. Sale por stderr, o a un fichero con `--log`, y por stdout solo
va la respuesta final.

## 11. Idioma

Código y README en inglés. Este fichero, en español.

## 12. Fallos corregidos tras la primera versión

Se revisó el código por partes buscando cómo romperlo. Salieron 16 fallos que se podían
reproducir y uno más al ejecutarlo en Windows. Un error del proveedor tumbaba la ejecución
entera. Un HTTP 200 sin `choices`, que es como llegan algunos errores y los filtros de
contenido, acababa en un `KeyError`. Con Docker instalado pero apagado no se pasaba bien
al modo local. En Windows hubo que tocar sobre todo la codificación de la salida y el
borrado de los temporales.

El núcleo pasó de 488 a 609 SLOC.

## 13. Cambios de la versión 0.2.0

En la primera versión un `rm -rf /` pedía permiso, y el revisor por defecto era una
función que siempre decía que sí. Desde la 0.2.0 la deny-list bloquea y no lo puede
aprobar nadie. La allowlist siguió con el mismo problema hasta la 0.3.0.

El sandbox local heredaba las variables del host, con la API key dentro, y ya no. Cuando
no había Docker la CLI avisaba y seguía en el host. Ahora no arranca si no le pasas
`--no-docker` o `--approve`.

Lo demás es para poder comparar plugins en benchmarks públicos. `Agent.run_result()`
devuelve los pasos, el tiempo, los tokens y por qué acabó, y el log lleva un `config_sha`
que agrupa los runs hechos con la misma configuración. Con `HUSK_PARAMS` se fijan la
temperatura y la semilla.

Primero se limpió hasta 560 SLOC, y con todo esto quedó en 751.

## 14. Cambios de la versión 0.3.0

Salen de comparar el README con el código. El principal es el de `Safety()`, que sin
revisor ahora deniega (#8). Los otros dos que rompen cosas están en el `CHANGELOG.md`. El log se dejaba fuera los argumentos inválidos, el resumen de
la compactación y la última respuesta.

En la deny-list entró `find / -delete`. La primera regla bloqueaba cualquier `find` con
`-delete` que empezara en la raíz o en la carpeta del usuario, y ahí caía también una
limpieza normal como `find ~ -name '*.pyc' -delete`. Se corrigió en otro commit 14
minutos después, y ahora solo bloquea el que no lleva ningún filtro.

## Próximos pasos

Medirlo en un benchmark público. Los adaptadores están en
[husksec](https://github.com/fernandoirun/husksec), que es la primera capa de
herramientas hecha encima.

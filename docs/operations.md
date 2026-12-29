# Operación y comprobación real

## Ejecución

Ejecutar desde el repositorio siguiendo el [arranque manual](../README.md#arranque-manual).
Para usar otra configuración, pasar `--config RUTA`; su contrato está en
[configuration.md](configuration.md).

`linphone-duck.sh` se conserva como lanzador de compatibilidad, sin lógica de audio;
requiere tener el módulo y `linphone-duck.py` junto a él, y el intérprete con las
dependencias en `PATH` (o en `PYTHON`). El servicio `linphone-duck.service` es el
legado: la instalación definitiva con systemd corresponde a otro issue. Para
probar manualmente, detener cualquier instancia anterior, incluido ese servicio
si está instalado (`systemctl --user stop linphone-duck.service`), y no ejecutar
dos instancias simultáneas.

## Diagnóstico y recuperación

`--inspect` enumera streams sin escribir volumen ni mute. No arrancar una segunda
instancia del daemon para diagnosticar: utilizar ese modo de inspección.

Los errores de configuración terminan con código 2. El daemon reintenta conexiones
fallidas; `--inspect` termina con código 1 ante fallos de conexión o enumeración.
Un fallo de enumeración con conexión activa termina el daemon con código 1. Los
fallos de escritura de un stream se registran y se reintentan durante el sondeo.
Consultar el [contrato de reconexión](behavior.md#reconexión) y las garantías de restauración
en [behavior.md](behavior.md#parada-del-daemon). Una parada con originales pendientes
o un fallo al cerrar el backend también termina con código 1. Buscar en los logs
`Could not restore` y `Unrestored target identities` para identificar los streams
afectados. Si la restauración falla o el proceso termina
abrutamente, comprobar y ajustar manualmente el volumen de los objetivos.

`Audio server unavailable` indica un intento de reconexión, y
`starting a new stream session` indica que se ha creado una conexión nueva. Si se
registra `Volume writes suspended after disconnect`, el daemon sigue enumerando
pero no escribe volúmenes hasta reiniciarlo. Ni terminar la llamada ni otra
reconexión eliminan esa suspensión. Comprobar y corregir manualmente los volúmenes
de todos los objetivos antes de reiniciar el daemon: el servidor o la aplicación
pueden haber conservado el volumen reducido. No aplicar el factor inverso de forma
automática. La suspensión implica salida con código 1 al detenerlo, aunque la
conexión ya se haya recuperado.

## Comprobación real de reconexión

Pendiente de ejecutar en la sesión de usuario con `pipewire-pulse`. Esta prueba
interrumpe el audio y queda fuera de `./check.sh`. Registrar versiones, configuración,
commit, volúmenes por canal y logs según el registro de resultados de este documento.

1. Con Linphone sin streams y Brave reproduciendo, iniciar una sola instancia del
   daemon y guardar `--inspect`.
2. Reiniciar manualmente `pipewire-pulse` con
   `systemctl --user restart pipewire-pulse.service`; comprobar la espera entre
   intentos y la conexión nueva sin reiniciar el daemon.
3. Guardar otra inspección: los índices pueden reutilizarse. Iniciar la llamada de
   prueba y comprobar que cada objetivo usa sus volúmenes de la sesión nueva,
   conserva el balance y restaura esos valores al terminar la llamada.
4. Repetir la interrupción durante ducking. Comprobar el mensaje de suspensión y
   las identidades pendientes, la reconexión y la ausencia de nuevas escrituras,
   tanto durante la llamada como después de terminarla o abrir otro objetivo.
   Detener el daemon (código 1), comprobar/corregir manualmente los volúmenes y
   reiniciarlo; verificar una nueva atenuación y restauración sobre esa base.
5. Comprobar por separado Ctrl+C y SIGTERM durante los reintentos, sin que se inicie
   otro intento tras la petición de parada. Confirmar que Linphone y Discord
   conservan sus volúmenes y mute en todas las etapas.

Registrar resultados correctos, fallidos y no ejecutados. Las pruebas simuladas no
establecen si las aplicaciones conservan sus volúmenes tras el reinicio real.

## Comprobación real de Linphone y pipewire-pulse

Pendiente de realizar en una sesión con ambas aplicaciones. Registrar versiones
de Linphone, PipeWire y Python, y confirmar que se usa `pipewire-pulse` (por
ejemplo `systemctl --user status pipewire-pulse.service`). Usar una llamada de
prueba y guardar la salida JSON de este comando en cada etapa:

```sh
.venv/bin/python -m audio_duckd --inspect
```

`--inspect` es de solo lectura y muestra identidad, dirección, volúmenes, mute y
`corked`. Se puede ejecutar en otra terminal mientras corre el daemon.

| Etapa | Qué comprobar |
| --- | --- |
| Linphone abierto sin llamada | No debe haber streams de Linphone si se quiere aproximar llamada con esta política. |
| Brave reproduciendo, antes de llamar | Anotar índice y volumen de cada canal, incluido uno con balance desigual. |
| Llamada entrante/saliente, timbre y conexión | Registrar cuándo aparecen los streams y cuándo Brave pasa al volumen original × 0,2. |
| Llamada en silencio durante 10 s | Los streams deben persistir y Brave seguir atenuado. |
| Micrófono silenciado y reactivado desde Linphone | Registrar si persisten captura o reproducción; Brave debe seguir atenuado. |
| Micrófono silenciado desde el sistema | Repetir la comprobación; no se debe escribir ningún mute. |
| Nueva reproducción/pestaña de Brave durante llamada | Su stream también debe multiplicar su volumen por 0,2. |
| Discord abierto durante la prueba | Su volumen y mute deben conservarse, igual que los de Linphone. |
| Cambiar manualmente Brave durante llamada | En aproximadamente 0,5 s debe volver al original × 0,2. |
| Colgar, tanto local como remotamente | Registrar cuándo desaparece el último stream de Linphone y confirmar la restauración por canal. |
| Ctrl+C o SIGTERM durante llamada | Brave debe restaurarse y Linphone/Discord conservar volumen y mute. |

Repetir la etapa de parada por separado con Ctrl+C y SIGTERM, reiniciando el daemon
y anotando de nuevo los originales antes de cada prueba. Comprobar el código de
salida, la restauración de todos los streams supervivientes y el cierre del proceso;
incluir un objetivo que desaparezca antes de la parada. Esta aceptación real sigue
pendiente; las pruebas automáticas solo validan el flujo con un backend simulado.

Si una etapa falla, guardar JSON antes/después, versiones y logs del daemon.
**El ciclo de vida real de Linphone sigue sin verificar** hasta completar estas
pruebas; no se debe dar por cerrado ese criterio solo con el backend simulado.

## Comprobación del aislamiento de Discord

La prueba preliminar y las limitaciones observadas están en el
[registro de #6](https://github.com/Raposo93/audio-duckd/issues/6#issuecomment-8149589360).
Queda pendiente repetirla con el monitor implementado en [#6](https://github.com/Raposo93/audio-duckd/issues/6).
Realizarla en una sesión de prueba con PipeWire, `pipewire-pulse`, Discord, Brave
y Linphone. Registrar también la versión del gestor de sesión. El resultado
determina si la captura directa es viable para el backend.

La [API de libpulse](https://www.freedesktop.org/software/pulseaudio/doxygen/stream_8h.html)
permite asociar una captura a un único índice de reproducción con
`pa_stream_set_monitor_stream()` antes de abrirla. El
[servidor Pulse de PipeWire](https://github.com/PipeWire/pipewire/blob/1.2.0/src/modules/module-protocol-pulse/pulse-server.c)
traduce esa petición a un destino en su grafo. Comprobar los enlaces y la señal
en la versión instalada, incluso si la apertura devuelve éxito.

1. Dejar parado el daemon y usar `--inspect` para localizar un **stream de
   reproducción** de Discord. Con `pactl list sink-inputs` localizar su salida
   actual y con `pactl list sinks` obtener el nombre exacto de su fuente monitor.
   Volver a comprobar el índice y el cliente de Discord antes de cada captura.
2. Con `parec` y FFmpeg disponibles, sustituir `INDEX` y `MONITOR` por esos
   valores. El comando usa ventanas de 50 ms a 48 kHz y muestra solo RMS en dBFS.
   Los datos PCM pasan por una tubería en memoria. El límite de 30 s permite
   repetir cada etapa por separado. Estas herramientas son para esta prueba.

   ```sh
   timeout 30s parec --raw --format=s16le --rate=48000 --channels=2 \
     --client-name=audio-duckd-discord-test --stream-name=audio-duckd-discord-test \
     --monitor-stream=INDEX --device=MONITOR \
     --property=node.dont-fallback=true --property=node.dont-reconnect=true \
     --property=node.dont-move=true |
     ffmpeg -hide_banner -loglevel warning -f s16le -ar 48000 -ac 2 -i pipe:0 \
       -af 'asetnsamples=n=2400:p=0,astats=metadata=1:reset=1,ametadata=mode=print:key=lavfi.astats.Overall.RMS_level:file=-:direct=1' \
       -f null -
   ```

3. Mientras corre la captura, usar `pw-link -l` para comprobar que las entradas
   del nodo `audio-duckd-discord-test` solo reciben enlaces desde la reproducción
   de Discord. Si aparece un enlace desde el micrófono, la mezcla de salida u otra
   aplicación, detener la prueba y registrar un fallo de aislamiento.
4. Con Discord en silencio y su stream aún presente, reproducir audio en Brave,
   luego en Linphone, y hablar en el micrófono sin retorno local. El RMS de Discord
   debe mantenerse en el nivel de fondo. Pedir a otra persona que hable en Discord
   y comprobar que el RMS sube también con Brave reproduciendo simultáneamente.
   Repetir con cada stream de Discord cuando haya varios. Registrar también si un
   cambio de volumen o ensordecimiento en Discord modifica la lectura.
5. Mover Discord a otra salida y después cerrar su stream mientras otra aplicación
   sigue reproduciendo. Comprobar que la captura queda aislada o se queda sin
   muestras. Si hay que abrirla de nuevo, volver a resolver el índice y la fuente
   monitor, repetir los controles y verificar que cerrar `parec` deja Discord audible.

Una captura sin muestras no demuestra silencio. Registrar por separado la ausencia
de muestras, el RMS con muestras silenciosas y los errores de apertura. Conservar
solo niveles, versiones y observaciones.

Para validar el monitor implementado, repetir los controles de enlaces, señal,
movimiento y desaparición con este comando en lugar de la tubería:

```sh
.venv/bin/python -m audio_duckd --monitor-discord
```

Cada línea JSON incluye `status`, `rms_dbfs` y `streams`. Cada stream indica
identidad y salida. `measured` da un nivel numérico, `silent` representa −∞,
`no_samples` indica que no se completó una ventana y `error` incluye el motivo
en el stream afectado. Los tres últimos estados llevan `rms_dbfs: null`.
Comprobar el agregado con varias reproducciones de Discord y usar Ctrl+C para
verificar que se retiran los monitores sin interrumpir la escucha.

## Comprobación real de actividad de Discord

Pendiente para [#7](https://github.com/Raposo93/audio-duckd/issues/7).
En `--monitor-discord`, observar `active` junto a los niveles y estados por
flujo. Con los parámetros efectivos anotados, comprobar que el ruido de fondo
y los picos breves dejan `active` en `false`. La voz sostenida debe activarlo
tras el ataque y las pausas breves entre palabras deben conservarlo.

Durante voz remota sostenida, probar por separado silenciar el micrófono propio
y ensordecer Discord. Registrar si la reproducción medida cambia con cada
control. Cuando cese, comprobar que la actividad se libera tras la espera
configurada, teniendo en cuenta la caducidad de lecturas si dejan de llegar
muestras. Repetir al cerrar el último flujo y guardar solo el JSON y las
observaciones. El modo de medición únicamente observa estos controles.

## Comprobación real de atenuación combinada

Pendiente para [#8](https://github.com/Raposo93/audio-duckd/issues/8). En el modo
normal, anotar los volúmenes por canal de Brave, Linphone y Discord con
`--inspect`. Probar primero cada causa por separado. Repetir con ambas causas
activas, en ambos órdenes de entrada y de salida. Verificar que Brave recibe
un solo factor, queda atenuado cuando termina la primera causa y recupera su
volumen al terminar la segunda. Con ambos flujos activos, abrir una nueva
reproducción de Brave y verificar que se atenúa y restaura por separado.

Silenciar el micrófono de Linphone con su flujo presente y comprobar que la
causa sigue activa. Comprobar que Linphone y Discord conservan su volumen y mute.
Los mensajes `Ducking activity` indican las causas observadas y la decisión
combinada. Registrar el efecto audible con los parámetros predeterminados.

## Calibración de Discord

En una llamada de prueba con otra persona, usar la salida y el volumen de Discord
habituales. Dejar parado el daemon para que la prueba se oiga sin atenuación.
El comando usa el selector de Discord y la duración de ventana de la configuración
indicada. Omitir `--config` para usar los valores predeterminados.

```sh
.venv/bin/python -m audio_duckd --calibrate-discord 15 --config config.json
```

Indicar entre 5 y 60 segundos por fase. Cada fase avisa con 3 segundos de
antelación. En la primera, mantener la llamada abierta y pedir silencio al
interlocutor. En la segunda, pedirle que hable a su volumen habitual de forma
sostenida. Se muestran niveles RMS agregados en dBFS y se resume el rango y
la mediana de cada fase. Las ventanas sin muestras se excluyen y el silencio
digital cuenta como una ventana válida.

La sugerencia requiere al menos cinco lecturas y la mitad de las esperadas en
cada fase, sin errores de captura. Compara el percentil 95 del fondo con el
percentil 20 del habla y requiere al menos 6 dB de separación. Si el primer
percentil indica silencio digital, se usa −90 dBFS como referencia para el cálculo.
Los dos umbrales sugeridos quedan entre esas referencias, con el de activación
por encima del de desactivación.

Copiar los valores sugeridos al objeto `discord` de un archivo JSON, conservando
las demás opciones. Consultar el [contrato de configuración](configuration.md).
Si se partió de los valores predeterminados, copiar `config.example.json` como
punto de partida. La herramienta solo imprime niveles y sugerencias. Procesa
el audio en memoria y deja la configuración y los volúmenes intactos.

El efecto del control de volumen de Discord depende del punto de captura y la
configuración de audio. Comparar el RMS con voz sostenida antes y después de un
cambio de volumen. Repetir la calibración a su ajuste habitual si cambia el RMS.

Para la aceptación real de [#9](https://github.com/Raposo93/audio-duckd/issues/9),
ejecutar `--monitor-discord --config config.json` con los valores guardados.
Comprobar que `active` se activa con habla sostenida y se libera tras el silencio
configurado. Registrar también una fase sin reproducción de Discord para
comprobar que el calibrador se abstiene. Esta validación sigue pendiente.

## Registro de resultados

Registrar fecha con zona horaria, commit y cambios locales, versiones, configuración
efectiva, etapas ejecutadas y resultados observados. Conservar los JSON y logs
localmente; revisar su contenido antes de compartirlos y no versionar registros
de una sesión de usuario. Distinguir resultados correctos, fallidos y no ejecutados.
No ejecutar llamadas ni cambiar servicios como parte de la validación local.

# Configuración

Sin `--config` se usan los valores predeterminados de
[config.example.json](../config.example.json). Para personalizarlos, copiar ese
archivo y pasar la ruta explícitamente (también funciona con `--inspect`):

```sh
.venv/bin/python -m audio_duckd --config config.example.json
```

El archivo es JSON UTF-8. Todos los campos son opcionales y los omitidos conservan
su valor predeterminado; no se busca automáticamente ningún archivo ni se recarga
durante la ejecución. Reiniciar el daemon para aplicar cambios. Un archivo ausente,
JSON inválido, claves desconocidas o duplicadas y valores inválidos producen un
mensaje de error y salida con código 2 **antes de conectar o modificar audio**.

| Parámetro | Predeterminado | Significado y validación |
| --- | --- | --- |
| `applications.linphone` | `["linphone"]` | Binarios cuya presencia en reproducción o captura activa el ducking. |
| `applications.discord` | `["Discord"]` | Binarios reservados para Discord, excluidos de los objetivos. |
| `applications.targets` | `["brave"]` | Binarios cuyos streams de reproducción se atenúan. |
| `attenuation_mode` | `"proportional"` | Modo de atenuación. Admite solo `"proportional"` y `"fixed"`. |
| `attenuation_factor` | `0.2` | En `proportional`, multiplicador del original de cada canal. En `fixed`, techo de volumen para el canal más alto. Número finito entre 0 y 1, ambos incluidos. |
| `attenuation_ramp_seconds` | `0.2` | Duración de la rampa hacia el factor de atenuación, en segundos. Finita y no negativa. Cero aplica el factor de inmediato. |
| `restoration_ramp_seconds` | `0.5` | Duración de la rampa hacia el volumen original, en segundos. Finita y no negativa. Cero restaura de inmediato. |

Los valores iniciales de 200 y 500 ms favorecen una entrada rápida y una
recuperación más pausada. Son puntos de partida para la prueba auditiva. Las
rampas no cambian los tiempos de detección de actividad de Discord.

Con `proportional`, los valores 80 %, 50 % y 10 % pasan a 16 %, 10 % y 2 %
cuando el factor es 0,2. Con `fixed` pasan a 20 %, 20 % y 10 %. El modo fijo
reduce todos los canales del stream en la misma proporción, según el canal
más alto del original. Cero lleva el volumen a cero en ambos modos. Uno
conserva el original en modo proporcional y limita los volúmenes superiores
al 100 % en modo fijo. Los streams silenciosos permanecen a cero.

Cada selector es el nombre exacto y sensible a mayúsculas de
`application.process.binary`, tal como aparece en `--inspect` tras retirar el
sufijo ` (deleted)`. Las tres listas deben ser no vacías, sin duplicados ni
solapamientos entre ellas. No se permiten rutas, espacios ni comodines. Se pueden
incluir varios binarios por aplicación si la instalación usa variantes.
Seleccionar Brave afecta a **todos sus streams coincidentes, sin distinguir
pestañas**, páginas ni perfiles. Solo se modifican streams de reproducción de los
objetivos; los selectores de Linphone y Discord quedan excluidos también en el
backend de escritura.

### Contrato de parámetros de Discord

El medidor de Discord usa `sample_interval_seconds` como duración de la ventana
RMS. Los umbrales y tiempos de transición determinan el campo `active` en
`--monitor-discord` y la causa de Discord en el modo normal.

| Campo dentro de `discord` | Predeterminado | Unidad, semántica y validación |
| --- | --- | --- |
| `activation_threshold_dbfs` | `-40.0` | Nivel RMS en dBFS; activar con nivel >= umbral durante `attack_seconds`. Finito y <= 0. |
| `deactivation_threshold_dbfs` | `-45.0` | Nivel RMS en dBFS; desactivar con nivel <= umbral durante `release_seconds`. Finito y <= umbral de activación. |
| `attack_seconds` | `0.15` | Segundos continuos por encima del umbral de activación; finito y >= 0. |
| `release_seconds` | `0.8` | Segundos continuos por debajo del umbral de desactivación; finito y >= 0. |
| `sample_interval_seconds` | `0.05` | Duración de la ventana RMS en segundos; finito y > 0. Se redondea a tramas enteras a 48 kHz, con un mínimo de una trama. |

El nivel será `20 * log10(RMS)` con amplitud normalizada a escala completa (1);
el silencio representa nivel -infinito, pero los umbrales configurados deben ser
finitos. Entre los umbrales se conserva el estado y se reinicia el temporizador
de transición pendiente. Los tiempos se miden con reloj monótono. Cero permite
la transición en la primera muestra que cumpla el umbral, o en la primera
observación de pérdida de señal para la liberación. Si ambos umbrales son iguales,
se evalúa solo la transición desde el estado actual, una por sondeo. Los
booleanos, cadenas y `null` no se aceptan como números en ningún parámetro.

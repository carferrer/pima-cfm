# Configuración de PIMA Alarms en Home Assistant

Esta guía cubre las 39 opciones de **PIMA 2026.12.29**. Las tablas indican los valores de una instalación nueva. Una actualización puede conservar ajustes distintos.

| Si quieres… | Consulta primero |
|---|---|
| Mantener las entidades existentes | [Temas MQTT, número de sensores y rutas de descubrimiento](#entidades-y-descubrimiento-mqtt) |
| Desactivar las consultas de salidas | [Quién detectará el disparo](#cómo-se-decide-el-estado-del-panel) y [cómo evitar también la lectura puntual](#qué-hace-la-consulta-de-mantenimiento) |
| Investigar pausas y reintentos de inicio de sesión | [Renovación de la sesión serie](#renovación-de-la-sesión-serie) |
| Comprobar si la central ha aceptado una orden | [Qué pasa si caduca la sesión al armar o desarmar](#si-caduca-la-sesión-al-armar-o-desarmar) |
| Elegir qué acciones muestra Home Assistant | [Botones reales y vistas previas](#botones-del-panel) |
| Saber si el panel o las automatizaciones pedirán un código | [Tabla de permisos por canal](#armado-desarmado-y-códigos) |
| Resolver un fallo al iniciar | [Combinaciones que impiden arrancar](#combinaciones-que-impiden-arrancar) |

### Índice de parámetros

- [Conexión a la central](#conexión-a-la-central)
- [Lecturas, salidas y disparos](#lecturas-salidas-y-disparos)
- [Renovación de la sesión serie](#renovación-de-la-sesión-serie)
- [Conexión MQTT y certificados](#conexión-mqtt-y-certificados)
- [Entidades y descubrimiento MQTT](#entidades-y-descubrimiento-mqtt)
- [Botones del panel](#botones-del-panel)
- [Armado, desarmado y códigos](#armado-desarmado-y-códigos)
- [API HTTP y HTTPS](#api-http-y-https)
- [Registro y diagnóstico](#registro-y-diagnóstico)
- [Incompatibilidades y opciones sin efecto](#incompatibilidades-y-opciones-sin-efecto)
- [Ejemplos y comprobación](#ejemplos-y-comprobación)

## Antes de cambiar opciones

Guarda una copia privada de la configuración. Haz los cambios cuando puedas operar la alarma localmente. Al reiniciar el complemento, las entidades pueden quedar temporalmente sin disponibilidad. Conserva los nombres de los temas MQTT si ya tienes automatizaciones. Si partes de la versión 2026.09.02, consulta también la [guía de actualización](UPGRADE-2026.12.md).

En YAML usa `true` y `false` sin comillas, números enteros para puertos e intervalos y texto entre comillas para códigos, incluso si solo contienen dígitos. Así se conservan los ceros iniciales. **Vacío** significa cadena vacía (`""`). Omitir una opción o pasar `null` hace que el programa use su valor predeterminado. Por ejemplo, omitir `mqtt_host` activa el servidor por defecto. Para desactivar MQTT hay que especificar `mqtt_host: ""` y habilitar HTTP.

El complemento necesita una conexión a la central y al menos una vía de acceso para los clientes. Son decisiones independientes. Por ejemplo, una central conectada por USB puede publicar por MQTT sin abrir la API HTTP.

## Conexión a la central

| Parámetro | Predeterminado | Qué controla y cuándo cambiarlo |
|---|---|---|
| `login` | Obligatorio | Código de instalador para abrir y renovar la sesión con la central. Texto de 4 a 6 dígitos del 0 al 9. Se necesita tanto en serie como por red. Guárdalo solo en las opciones privadas del complemento. |
| `zones` | `"32"` | Perfil de central para interpretar las tramas. Selecciona `"32"`, `"96"` o `"144"` según la capacidad de la central, aunque utilices menos entradas. Un perfil incorrecto puede impedir interpretar el estado. |
| `serialport` | Vacío | Ruta del dispositivo serie visible dentro del complemento. Para USB, usa una ruta estable que identifique el adaptador. Si la máquina es virtual, comprueba que el adaptador está asignado a la máquina y visible en HA. Deja `pima_host` vacío. |
| `pima_host` | Vacío | Nombre o dirección de la interfaz Ethernet de la central. Con valor, selecciona TCP y exige dejar `serialport` vacío. Es independiente del servidor MQTT. |
| `pima_port` | `10001` | Puerto TCP de la interfaz Ethernet de la central, de 1 a 65535. Solo se usa cuando se configura `pima_host`. |

Si dejas vacíos `serialport` y `pima_host`, el complemento busca dispositivos en `/dev/serial/by-path/`. Solo arranca por detección automática si encuentra exactamente uno. Si hay varios, indica la ruta correcta. Si no hay ninguno, revisa primero la asignación del dispositivo.

## Lecturas, salidas y disparos

| Parámetro | Predeterminado | Qué controla y cuándo cambiarlo |
|---|---|---|
| `poll_outputs` | `true` | Solicita las salidas físicas después de cada consulta de estado y respuesta de armado o desarmado. Si se activa, la respuesta es necesaria para considerar completo el estado. Desactivarlo reduce las consultas y deja las salidas como desconocidas. |
| `trigger_from_outputs` | `true` | Con lectura habitual de salidas, el panel MQTT indica `triggered` si está activa la salida 0 o la 1. Comprueba qué representan esas salidas en tu instalación. En `false`, el panel acepta los avisos de una automatización externa de confianza. |
| `session_keepalive_interval` | `0` | Mantenimiento experimental de la sesión serie, en segundos. `0` lo desactiva. Admite enteros de `60` a `3600`. Solo actúa por puerto serie con `poll_outputs: false`. Con `480`, el complemento intenta una lectura puntual de salidas tras ocho minutos. |

### Cómo se decide el estado del panel

| `poll_outputs` | `trigger_from_outputs` | Qué se consulta | Quién indica `triggered` |
|---|---|---|---|
| `true` | `true` | Estado y salidas en cada ciclo | El panel MQTT a partir de las salidas 0 y 1. |
| `true` | `false` | Estado y salidas en cada ciclo | Una automatización externa. Permite comparar las salidas con los avisos sin que aquellas decidan el aviso. |
| `false` | `true` | Estado, más el mantenimiento si se configura | Una automatización externa. Sin lectura habitual, el segundo ajuste queda sin efecto. |
| `false` | `false` | Estado, más el mantenimiento si se configura | Una automatización externa. Esta combinación deja explícita la decisión. |

En modo externo, la automatización puede publicar el texto `triggered`, `arming` o `disarming` sin retención en `<mqtt_topic>/status`. Limita ese permiso al emisor de confianza. Sin ese emisor, el panel pierde la indicación automática de disparo cuando desactivas cualquiera de los dos ajustes. Los sensores de zona en alarma siguen funcionando y por sí solos no ponen el panel en `triggered`.

**Antes de cambiar la fuente del aviso**, revisa qué automatizaciones dependen de `triggered` y si la fuente alternativa cubre todos los tipos de alarma necesarios. Estos ajustes del complemento no reprograman sirenas ni salidas físicas. Los efectos sobre notificaciones, luces y otros dispositivos dependen de las automatizaciones que hayas creado.

### Qué hace la consulta de mantenimiento

El intervalo se cuenta desde la primera lectura válida, una renovación de sesión, una orden de armado o desarmado completada o el último intento de mantenimiento. Tras reconectar se inicia otra cuenta. Cuando vence el intervalo se espera a la siguiente lectura autenticada y se da prioridad a las órdenes pendientes. Una consulta que ya ha empezado puede retrasar una orden nueva.

El complemento envía una única petición de lectura y descarta los valores de las salidas. Si llega una trama de estado válida entre medias, la procesa. Si falta la respuesta opcional, espera al siguiente intervalo para volver a intentarlo. Una desconexión del adaptador sí activa la recuperación de la conexión. Se conserva la renovación normal cuando la central indica que la sesión ha terminado.

- **Para evitar toda consulta de salidas**, usa `poll_outputs: false` y `session_keepalive_interval: 0`.
- **Para probar el mantenimiento**, compara renovaciones e intervalos durante periodos equivalentes. Que la central conteste a la petición no demuestra que haya prolongado la sesión.
- El intervalo de supervisión de la central (`Lcl.Mon.Interval`) y el mantenimiento de la conexión MQTT son independientes de esta opción. Poner `480` aquí no espacia las lecturas de sensores ocho minutos.

## Renovación de la sesión serie

Cuando la central envía `IDLE` durante una lectura normal, el complemento vuelve a identificarse con `LOGIN`. Los dos ajustes siguientes son experimentales. Solo cambian la espera antes del **primer** `LOGIN` de esa renovación. No cambian la frecuencia de lectura de la central ni solicitan salidas.

| Parámetro | Predeterminado | Qué controla y cuándo cambiarlo |
|---|---|---|
| `adaptive_serial_renewal` | `false` | En `false` responde de inmediato. En `true`, si el aviso llega pronto, espera hasta que la última lectura válida tenga 1,6 segundos de antigüedad, con un máximo de 200 ms de espera. Es independiente de `poll_outputs` y de `session_keepalive_interval`. |
| `renewal_pattern_extra_ms` | `0` | Entero de 0 a 200 milisegundos. Solo añade tiempo si está activa la espera adaptativa por serie y coincide el patrón descrito abajo. Con `0` se desactiva únicamente el tiempo extra. |

**Ejemplo de espera adaptativa.** Si `IDLE` llega 1,5 segundos después de la última lectura, la espera base es de 100 ms. A partir de 1,6 segundos es de 0 ms. Si ya hay una orden pendiente, se omite la espera. Si llega una orden mientras se espera, el complemento lo comprueba cada 20 ms y corta la espera. La orden aún debe esperar a que el puerto quede libre.

**Cuándo se suma el tiempo extra.** Se mide desde la trama de estado autenticada (`SYSTEM`) que confirmó la renovación anterior hasta la última trama `SYSTEM` autenticada antes del primer `IDLE`. Al arrancar o recuperar la conexión hace falta una renovación correcta para tener esa referencia. Si el intervalo redondeado está entre 595 720 y 595 760 ms, ambos incluidos, se aplica el tiempo extra. Se omite si a la última lectura le quedan 200 ms o menos de vigencia.

La espera total solicitada nunca supera **200 ms**. Con 130 ms de espera base y 100 ms extra se solicitan 200 ms en total. El intercambio posterior con la central puede durar más. Estos ajustes no añaden esperas al arrancar, al usar TCP, al reintentar el inicio de sesión, al tramitar órdenes ni al procesar respuestas de mantenimiento.

**Cómo evaluar el cambio.** Compara periodos similares sin cambiar el intervalo de la central. Activa primero solo la espera adaptativa. Si luego pruebas el tiempo extra, cambia únicamente ese valor. En `DEBUG`, `Serial renewal pattern` indica la coincidencia y el tiempo extra previsto. `Serial renewal timing` indica la espera total real. Compara los reintentos por renovación, las pausas entre lecturas y cualquier pérdida de disponibilidad. El patrón no garantiza menos reintentos. Para volver al comportamiento inicial, pon el tiempo extra en `0` y la espera adaptativa en `false`.

## Conexión MQTT y certificados

| Parámetro | Predeterminado | Qué controla y cuándo cambiarlo |
|---|---|---|
| `mqtt_host` | `"core-mosquitto"` | Nombre o dirección del servidor MQTT, sin esquema ni puerto. Con TLS debe coincidir con el certificado. Una cadena vacía desactiva MQTT, incluido el descubrimiento de entidades. |
| `mqtt_port` | `8883` | Puerto del servidor MQTT, de 1 a 65535. Son habituales 8883 con TLS y 1883 sin TLS. Cambiar el puerto por sí solo no cambia el cifrado. |
| `mqtt_user` | Vacío | Usuario del complemento en el servidor MQTT. Obligatorio con MQTT. Usa una cuenta dedicada con permisos limitados a los temas necesarios. |
| `mqtt_pass` | Vacío | Contraseña de esa cuenta. Obligatoria con MQTT, incluso si se usa certificado de cliente. No la publiques en registros, capturas ni ejemplos. |
| `mqtt_client_id` | Vacío | Identificador de la conexión MQTT. Si está vacío, el cliente gestiona la identificación automáticamente. Si lo fijas, elige uno único para evitar que dos clientes se expulsen al conectar. Es independiente del usuario. |
| `mqtt_tls` | `true` | Activa TLS 1.2 o posterior y comprueba el certificado y el nombre del servidor. Si lo desactivas con MQTT activo también debes autorizar expresamente la conexión sin cifrar. |
| `allow_insecure_mqtt` | `false` | Permite usar MQTT sin cifrar únicamente si `mqtt_tls` también está en `false`. En `true` con TLS activo se sigue comprobando el certificado. |
| `mqtt_ca` | Vacío | Ruta al archivo de autoridades de confianza del servidor MQTT cuando se usa una CA privada. Con TLS y este campo vacío se usan las autoridades del sistema. |
| `mqtt_cert` | Vacío | Ruta al certificado de cliente para TLS mutuo si lo requiere el servidor. Configúralo junto con `mqtt_key`. |
| `mqtt_key` | Vacío | Ruta a la clave privada correspondiente al certificado de cliente MQTT. Debe acompañar a `mqtt_cert`. Es distinta de la credencial `key` de HTTP. |

Para los certificados indica rutas legibles dentro del complemento, por ejemplo bajo `/ssl/`, que se monta en modo de solo lectura. Mantén las claves privadas fuera del repositorio. Con MQTT activo la pareja de certificado y clave se valida incluso si TLS está apagado, aunque los archivos solo se cargan con TLS.

**MQTT sin TLS** expone credenciales, órdenes y códigos a quien pueda observar el tráfico. Restringe los permisos del servidor según la [guía de seguridad](../SECURITY.md). La opción `allow_insecure_mqtt` no configura permisos ni aísla la red.

## Entidades y descubrimiento MQTT

| Parámetro | Predeterminado | Qué controla y cuándo cambiarlo |
|---|---|---|
| `mqtt_topic` | `"pima_alarm"` | Raíz de los temas de datos y órdenes. Al cambiarla hay que revisar permisos, automatizaciones y suscripciones que usen la ruta anterior. |
| `mqtt_discovery_prefix` | `"homeassistant"` | Raíz donde se anuncia la configuración de las entidades. Debe coincidir con la que escucha Home Assistant. Cambiarla puede dejar configuraciones retenidas en la ruta anterior. |
| `mqtt_discovery_max_zone` | `8` | Última zona anunciada, incluida. Entero de 0 hasta `zones`. Publica dos sensores por zona desde la 1. Con 96 se anuncian 192 sensores binarios. Con 0 se siguen anunciando el panel y el sensor de última lectura. |
| `cleanup_legacy_panel` | `false` | Limpieza temporal de una configuración de panel duplicada. Solo se usa si se ha confirmado que existe el duplicado y se han aislado los consumidores de descubrimiento. Normalmente se deja desactivada. |

Las dos raíces admiten segmentos de letras ASCII, números, guion y guion bajo, separados por una sola barra. Sin espacios, comodines, barras iniciales o finales ni segmentos vacíos. Por ejemplo, `edificio/alarma` es válido. Los identificadores de descubrimiento son fijos. Cambiar solo el tema no separa las identidades de dos centrales.

Reducir `mqtt_discovery_max_zone` limita los anuncios de sensores. No reduce la trama que envía la central ni elimina automáticamente las configuraciones retenidas de las zonas que quedan fuera del límite.

| Sufijo de `mqtt_topic` | Uso |
|---|---|
| `/command` | Órdenes sin retención. El complemento descarta las entregas marcadas como retenidas o duplicadas. |
| `/status` | Estado completo retenido. En modo externo también admite avisos de texto sin retención. |
| `/zones` | Zonas abiertas y en alarma. Se pueden actualizar antes de que llegue la respuesta de las salidas. |
| `/last_success` | Fecha y hora UTC de la última trama de estado válida, aunque no haya cambiado ningún sensor. |
| `/LWT` | Disponibilidad del panel y las zonas. Respeta las mayúsculas. |

### Limpieza de la ruta duplicada

Con el prefijo predeterminado se conserva `homeassistant/alarm_control_panel/pima_alarm/config`. La única ruta de panel que se intenta retirar es `homeassistant/alarm_control_panel/pima_alarm/pima_alarm/config`.

Si no hay duplicado, deja la limpieza desactivada. Si lo hay, sigue el [procedimiento completo de migración](UPGRADE-2026.12.md#panel-discovery-migration). Haz una copia privada y desconecta los consumidores de descubrimiento antes de activar la opción. El complemento no puede comprobar ese aislamiento. En cada conexión comprueba ambos registros retenidos durante un máximo de 15 segundos y solo intenta borrar el duplicado si coinciden la configuración esperada y la identidad del panel. Verifica el resultado y vuelve a `false` antes de reconectar los consumidores. Una eliminación en directo puede hacer que HA retire la entidad.

## Botones del panel

Los seis interruptores afectan a las acciones que se anuncian por MQTT a Home Assistant. Se pueden combinar libremente. Ocultar un botón no bloquea la orden directa correspondiente ni impide mostrar el estado real. El panel representa la partición 1. Home Assistant decide la traducción y el orden de los botones.

| Parámetro | Predeterminado | Acción si se muestra |
|---|---|---|
| `show_arm_home` | `true` | **En casa** solicita el armado parcial `home1`. |
| `show_arm_night` | `true` | **Noche** solicita el armado parcial `home2`. |
| `show_arm_away` | `true` | **Ausente** solicita el armado total `full_arm`. |
| `show_arm_vacation` | `false` | **Vacaciones** es una vista previa. No arma la central. |
| `show_arm_custom_bypass` | `false` | **Armado con exclusión personalizada** es una vista previa. No excluye zonas ni arma la central. |
| `show_trigger` | `false` | **Disparar** es una vista previa. No dispara la alarma ni altera cómo se detecta `triggered`. |

Para uso normal deja los tres últimos apagados. Si los activas, al pulsarlos se envía una solicitud MQTT `panel_request` sin código que el complemento registra y descarta. **Desarmar** es una acción integrada en el panel. Su permiso se controla mediante `allow_remote_disarm`, sin un interruptor de visibilidad propio.

## Armado, desarmado y códigos

| Parámetro | Predeterminado | Qué controla y cuándo cambiarlo |
|---|---|---|
| `allow_remote_disarm` | `false` | Autoriza el desarmado remoto por MQTT y HTTP, con los requisitos de cada vía. Si está desactivado se rechaza el desarmado remoto incluso con un código correcto. El armado sigue disponible. |
| `command_code` | Vacío | Código de órdenes de 6 a 12 dígitos del 0 al 9, como texto y distinto de `login`. Si lo defines, se exige en **todos** los armados y desarmados por MQTT y HTTP. El panel MQTT solicita el código y las automatizaciones deben aportar el campo `code`. |

La tabla presupone que el canal está habilitado y que hay una lectura vigente. Todas las peticiones HTTP requieren además la credencial `key`, incluso la consulta de estado.

| `allow_remote_disarm` | `command_code` | Armar por MQTT o HTTP | Desarmar por MQTT | Desarmar por HTTP |
|---|---|---|---|---|
| `false` | Vacío | Sin código | Bloqueado | Bloqueado |
| `false` | Definido | Con código | Bloqueado | Bloqueado |
| `true` | Vacío | Sin código | Sin código | Bloqueado |
| `true` | Definido | Con código | Con código | Con código |

**Si permites desarmar sin código, cualquier cliente que pueda publicar en el tema de órdenes puede desarmar por MQTT.** Verifica los permisos efectivos del servidor antes de habilitarlo. El código de instalador, la contraseña MQTT, el código de órdenes y la credencial HTTP tienen funciones distintas. No los reutilices.

Se admiten hasta 30 solicitudes de armado o desarmado por minuto y hasta cinco comprobaciones de código por minuto, incluidas las correctas.

### Si caduca la sesión al armar o desarmar

Las órdenes MQTT y HTTP tienen **cinco segundos desde que entran en la cola para comenzar el envío**. Ese plazo incluye la espera por el puerto y cualquier inicio de sesión previo. En una conexión serie hay dos casos.

- **Antes del envío** (`IDLE before dispatch` en `INFO`). El complemento renueva la sesión y vuelve a comprobar el plazo original, la disponibilidad y si se ha solicitado la parada. Si la orden ha vencido o se ha cancelado, no la envía.
- **Después del envío** (`IDLE after dispatch` en `INFO`). El complemento recupera la sesión para leer el estado de las particiones solicitadas. Puede reintentar el inicio de sesión, pero nunca repite la orden física.

### Cómo se confirma el armado o el desarmado

El complemento comprueba todas las particiones solicitadas en la primera respuesta completa y autenticada. Si alguna todavía muestra otro modo, aprovecha las lecturas normales durante **hasta seis segundos adicionales**. El plazo de envío de cinco segundos se mantiene. No hay consultas adicionales, el puerto queda libre entre lecturas y la orden nunca se reenvía. Una nueva orden sustituye la comprobación anterior.

Al armar la partición 1, si la central repite el estado anterior o solo cambia el acuse de recibo, se aplaza esa publicación para conservar la indicación transitoria `arming`. Cualquier cambio de particiones, zonas, fallos o salidas se sigue publicando de inmediato. Al pedir un desarmado o reconectar MQTT se publica el estado real disponible. Se mantienen las reglas de `triggered`, las lecturas obligatorias de salidas, la disponibilidad y el sensor de última lectura.

Si vence el plazo o se pierde la comunicación, aparece `Alarm command not confirmed` en `WARNING`. La siguiente lectura completa actualiza el panel aunque el modo siga igual. Comprueba el estado de las particiones antes de decidir si envías otra orden. Ni el inicio de sesión ni el acuse de recibo bastan para confirmar el modo.

## API HTTP y HTTPS

| Parámetro | Predeterminado | Qué controla y cuándo cambiarlo |
|---|---|---|
| `http_enabled` | `false` | Activa la API. Se puede usar junto con MQTT o como única vía de acceso. Permite consultar y armar sin configurar `command_code`, pero el desarmado por HTTP siempre requiere ese código. |
| `http_host` | `"127.0.0.1"` | Dirección de escucha dentro del contenedor. Solo `127.0.0.1`, `::1` y `localhost` se admiten sin certificado. Cualquier otra dirección, incluida `0.0.0.0`, exige `ssl_cert`. |
| `port` | `7777` | Puerto de escucha interno. Con la API activa debe estar entre 1024 y 65535. El manifiesto de HA solo contempla publicar el puerto interno `7777/tcp` y lo deja sin asignar por defecto. Cambiar este campo no modifica el mapeo de red. |
| `key` | Vacío | Credencial obligatoria al activar HTTP. Genera un valor aleatorio de al menos 32 caracteres con letras ASCII, números, guion y guion bajo. Se envía en la cabecera `Authorization: Bearer <credencial>`. No lo pongas en la URL. |
| `ssl_cert` | Vacío | Ruta al certificado del servidor HTTPS. Al definirla con la API habilitada se activa TLS 1.2 o posterior, incluso en la interfaz local. Si se omite `ssl_key`, el archivo debe contener también la clave privada. |
| `ssl_key` | Vacío | Ruta a la clave privada del servidor si se almacena por separado. Con la API activa requiere `ssl_cert`. No interviene en la conexión MQTT. |

La dirección local corresponde al propio contenedor. Activar la API no la publica automáticamente en la red. Evita exponerla a Internet. Para consultar el estado se usa `GET /pima/status`. Las órdenes se envían a `POST /pima` como JSON. Una respuesta `202` confirma la entrada en la cola. Verifica después el resultado en el panel. Consulta los [detalles de la API](../DOCS.md#http-api).

## Registro y diagnóstico

| Parámetro | Predeterminado | Qué controla y cuándo cambiarlo |
|---|---|---|
| `log_level` | `"WARNING"` | Severidad mínima. De menor a mayor detalle, `CRITICAL`, `ERROR`, `WARNING`, `INFO` y `DEBUG`. Usa `DEBUG` para examinar tamaños y tiempos de trama, reintentos y mensajes `Serial session probe`. Restablece el nivel habitual al acabar para limitar el volumen de registros. |

El sensor **Última lectura correcta** avanza con cada trama de estado autenticada y válida. Las respuestas de salidas no actualizan esa hora. El sensor conserva su último valor durante una caída. El panel y las zonas pasan a no disponibles si el estado completo alcanza 15 segundos de antigüedad o falla una lectura obligatoria. Por eso puede aparecer una hora reciente y, a la vez, el panel no disponible si falló la consulta habitual de salidas.

**Si se interrumpe la comunicación serie**, una lectura normal que pasa siete segundos sin recibir ningún byte deja el panel sin disponibilidad. El complemento vuelve a escuchar una vez en el mismo puerto. Si vuelve a fallar, cierra el puerto e intenta reconectar con pausas crecientes de hasta 60 segundos. Mientras el panel esté sin disponibilidad se bloquea el envío de órdenes. La recuperación exige una lectura autenticada reciente y, si `poll_outputs` está activo, la lectura de salidas.

En el estado completo, `outputs: null` significa que no se han observado las salidas. `outputs: []` confirma que se leyeron y ninguna estaba activa.

## Incompatibilidades y opciones sin efecto

### Combinaciones que impiden arrancar

| Situación | Cómo corregirla |
|---|---|
| `serialport` y `pima_host` con valor | Selecciona una sola conexión a la central. Si ambos están vacíos, verifica la detección automática. |
| `mqtt_host: ""` y `http_enabled: false` | Activa al menos una vía de acceso. MQTT y HTTP pueden coexistir. |
| MQTT activo sin `mqtt_user` o sin `mqtt_pass` | Completa las dos credenciales. El certificado de cliente no sustituye estos campos. |
| MQTT activo con `mqtt_tls: false` y `allow_insecure_mqtt: false` | Configura TLS o acepta expresamente la excepción sin cifrado en una red aislada. |
| MQTT activo con solo uno de `mqtt_cert` y `mqtt_key` | Proporciona ambos o elimina los dos. |
| `mqtt_discovery_max_zone` superior a `zones` | Ajusta el último número anunciado a la capacidad elegida. |
| `session_keepalive_interval` de 1 a 59 | Usa `0` o entre `60` y `3600`. El formulario admite 1 a 59, pero la validación del complemento los rechaza, incluso si la función quedaría inactiva. |
| `renewal_pattern_extra_ms` negativo, superior a 200 o de tipo incorrecto | Usa un entero de `0` a `200`, sin comillas, aunque la espera adaptativa esté desactivada. |
| `command_code` igual a `login` o con formato incorrecto | Elige un código distinto de 6 a 12 dígitos o deja el campo vacío si no lo necesitas. |
| HTTP activo con `key` ausente o inválida, o con `port` inferior a 1024 | Configura una credencial válida y un puerto permitido. |
| HTTP activo fuera de las direcciones locales sin `ssl_cert`, o con `ssl_key` sin certificado | Usa un certificado con su clave o limita el servicio a una dirección local y retira ambos archivos de la configuración. |

También se rechazan nombres de opción desconocidos, tipos incorrectos y valores fuera de los límites indicados. Los tres puertos deben estar entre 1 y 65535 incluso si su transporte está desactivado. Los nombres de temas también se validan aunque MQTT esté apagado. Una ruta a un certificado inexistente o ilegible puede impedir el arranque cuando se intenta cargar. Una contraseña MQTT errónea puede dejar el proceso iniciado pero sin conexión al servidor.

### Combinaciones admitidas que pueden resultar confusas

| Si configuras… | Resultado efectivo |
|---|---|
| `poll_outputs: true` o conexión TCP con un intervalo de mantenimiento positivo | No se realiza ninguna lectura adicional de mantenimiento. |
| Conexión TCP con `adaptive_serial_renewal: true` | Se acepta la configuración. Las dos opciones de espera solo actúan por puerto serie. |
| `adaptive_serial_renewal: false` con `renewal_pattern_extra_ms` positivo y válido | El complemento arranca e ignora el tiempo extra. |
| `poll_outputs: false` y `trigger_from_outputs: true` | La detección por salidas queda inactiva. Se aceptan avisos externos. |
| `poll_outputs: true` y `trigger_from_outputs: false` | Se siguen leyendo las salidas y un fallo de lectura afecta a la disponibilidad. |
| `mqtt_tls: true` y `allow_insecure_mqtt: true` | Se sigue exigiendo TLS. No hay cambio automático a texto sin cifrar. |
| `allow_remote_disarm: true` sin código | MQTT permite desarmar. HTTP rechaza el desarmado incluso con una credencial HTTP válida. |
| `http_enabled: false` con `port`, `key` o certificados configurados | El complemento no abre la API. MQTT conserva su propia configuración. |
| MQTT desactivado con opciones de descubrimiento o botones activadas | No se publican entidades, botones ni órdenes por MQTT. HTTP no realiza descubrimiento en HA. |

## Ejemplos y comprobación

### Puerto serie y MQTT con TLS

Plantilla para una central de 32 zonas. Sustituye los marcadores **en la configuración privada**. El ejemplo presupone un único dispositivo serie detectable y un certificado del servidor válido para el nombre utilizado. Si dispones de una CA privada, añade `mqtt_ca`. Los ajustes omitidos conservan los valores predeterminados en una instalación nueva.

```yaml
login: "<codigo-instalador>"
zones: "32"
mqtt_discovery_max_zone: 32
mqtt_host: "mqtt.example.org"
mqtt_port: 8883
mqtt_user: "<usuario-mqtt>"
mqtt_pass: "<contrasena-mqtt>"
mqtt_tls: true
allow_insecure_mqtt: false
allow_remote_disarm: false
http_enabled: false
```

### Variaciones sobre una configuración existente

Son bloques parciales. Conserva las credenciales y los demás ajustes de tu instalación. Aplica solo el bloque que necesites.

**MQTT local sin TLS** en una red aislada, si el servidor escucha en el puerto 1883. Se mantienen los requisitos de usuario y contraseña. Comprueba los permisos del tema de órdenes antes de permitir el desarmado. Si usas TLS, omite este bloque.

```yaml
mqtt_port: 1883
mqtt_tls: false
allow_insecure_mqtt: true
```

**Alertas externas y prueba de mantenimiento por serie**. Úsalo solo si ya has validado la automatización que publica las alertas. Para suspender la prueba conserva las dos primeras líneas y devuelve el intervalo a `0`.

```yaml
poll_outputs: false
trigger_from_outputs: false
session_keepalive_interval: 480
```

**Espera adaptativa por puerto serie**. Este bloque mantiene desactivado el tiempo extra. Para probarlo después, cambia solo `renewal_pattern_extra_ms` y sigue las [indicaciones de comparación](#renovación-de-la-sesión-serie).

```yaml
adaptive_serial_renewal: true
renewal_pattern_extra_ms: 0
```

**Conexión Ethernet a la central**. Sustituye el nombre y confirma el puerto de la interfaz. Este cambio no modifica la conexión a MQTT.

```yaml
serialport: ""
pima_host: "panel.example.org"
pima_port: 10001
session_keepalive_interval: 0
```

### Después de guardar y reiniciar

1. Comprueba que el complemento está iniciado y que la versión instalada coincide con la esperada.
2. Si usas MQTT, verifica que hay un solo panel, que aparecen los modos deseados y que las entidades previas mantienen su identidad.
3. Comprueba que **Última lectura correcta** avanza aun sin cambios de zona. Contrasta los sensores anunciados con el doble de `mqtt_discovery_max_zone` y revisa posibles registros antiguos si hay más.
4. Si pruebas el mantenimiento, busca `Serial session probe` tras un intervalo completo. Para evaluar el resultado, compara también los inicios de sesión y las pausas de lectura. No es necesario armar, desarmar ni disparar la alarma para estas comprobaciones.

Consulta también las [opciones del complemento](../config.yaml), la [validación](../pima_config.py), el [comportamiento del servidor](../pima_server.py) y el [protocolo de la central](../pima.py).

# Versión 2027.01.01

- Confirma el armado y el desarmado con las lecturas normales durante hasta seis segundos adicionales, sin reenviar la orden ni realizar consultas extra.
- Evita que una respuesta duplicada interrumpa la indicación de armado en Home Assistant. Los cambios reales de estado y las alarmas siguen teniendo prioridad.
- Avisa si vence el plazo de confirmación o se pierde la comunicación.
- Actualiza la base del complemento a Python 3.15 e incorpora la guía de configuración en español y las mejoras de mantenimiento.

Se mantienen las entidades MQTT y la configuración existente.

# Versión 2026.12.29

- Si la central envía IDLE antes de una orden por puerto serie, el complemento
  renueva la sesión y vuelve a comprobar que puede enviarla dentro del plazo
  original de cinco segundos.
- Si llega IDLE después del envío, recupera la sesión y comprueba el estado
  de las particiones solicitadas sin repetir el armado ni el desarmado.
- Vuelve a publicar el estado real aunque siga igual para corregir indicaciones
  transitorias de armado o desarmado. El registro distingue las dos fases de
  la renovación y avisa si el estado solicitado sigue sin confirmarse.
- No requiere cambios de configuración.

# Versión 2026.12.27

- Añade `renewal_pattern_extra_ms`, una prueba opcional para la renovación
  serie con espera adaptativa. El valor predeterminado es 0 y conserva el
  comportamiento de la versión anterior.
- La espera adicional solo se aplica al primer LOGIN si entre la lectura
  que confirmó la renovación anterior y la última lectura válida han pasado
  entre 595,720 y 595,760 segundos. La espera total solicitada sigue limitada
  a 200 ms. Las órdenes pendientes mantienen la prioridad.
- El registro DEBUG muestra las coincidencias y el tiempo adicional previsto.
  Queda por comprobar en la central si disminuyen los reintentos.

# Versión 2026.12.21

- Añade `adaptive_serial_renewal`, una opción experimental desactivada por
  defecto. Si llega una trama IDLE antes de 1,6 s desde la última lectura
  correcta, permite esperar hasta 200 ms antes del primer LOGIN serie.
- Las órdenes pendientes tienen prioridad sobre la espera. Se conserva el
  único reintento al recibir otra trama IDLE válida. El registro DEBUG
  indica la antigüedad de la lectura y la espera aplicada.
- No requiere cambios de configuración. Queda por comprobar en la central
  si la espera reduce los reintentos.

# Versión 2026.12.20.04

- Distingue en DEBUG el silencio del puerto, las tramas incompletas o
  inválidas y los posibles fallos de CRC. Registra los fallos de apertura,
  lectura y escritura sin mostrar tramas ni credenciales.
- Tras el primer silencio en una sesión serie activa, marca el panel como
  no disponible y escucha una vez más sin cerrar el puerto. Si persiste
  el silencio, vuelve a abrirlo con esperas progresivas.
- Durante la renovación serie, permite un único reintento anticipado de
  LOGIN al recibir otra trama IDLE válida. La mejora de tiempo depende
  de la respuesta de la central y queda pendiente de validación real.
- No requiere cambios de configuración.

# Versión 2026.12.20.03

- Cambia el mantenimiento experimental de la sesión serie. Cuando vence el
  intervalo, la petición de lectura de salidas sustituye a la confirmación
  de una trama de estado válida y autenticada. Se descartan los valores de
  las salidas y se siguen procesando los estados intermedios.
- Conserva la prioridad de las órdenes pendientes y la renovación habitual.
  No requiere cambios de configuración. El valor predeterminado de
  `session_keepalive_interval` sigue siendo `0`.
- Añade pruebas de la secuencia de tramas y de fallos de comunicación.
  Queda pendiente comprobar en una central real si se prolonga la sesión.

# Versión 2026.12.20.02 (experimental)

- Añade `session_keepalive_interval`, desactivado por defecto. Permite
  probar una lectura puntual de salidas para mantener la sesión serie.
- Descarta los valores de esa consulta, conserva la renovación habitual
  y mantiene la detección de disparos y la disponibilidad existentes.

# Versión 2026.12.20.01

- Añade opciones de visualización para Vacaciones, Armado con exclusión
  personalizada y Disparar. Las tres quedan desactivadas por defecto y
  carecen de orden física asociada en este complemento.
- Conserva En casa, Noche y Ausente y la política de desarmado existente.

# Versión 2026.12.20 (2026-12-19)

- Renueva una sesión serie activa al recibir la primera trama de reposo válida.
- Recupera la sincronización tras tramas dañadas sin alargar la vigencia del estado.
- Permite seleccionar los modos de armado que anuncia el panel MQTT.
- Muestra la versión del complemento en la ficha del dispositivo MQTT.

# Versión 2026.12.19 (2026-12-19)

El complemento espera hasta siete segundos al inicio de cada trama de
identificación por puerto serie. Esto permite recuperar la sesión cuando
la central envía tramas de reposo espaciadas más de cinco segundos.
Se mantienen el límite de disponibilidad de 15 segundos, la validación de
tramas y los identificadores MQTT existentes.

# Versión 2026.09.02 (2026-09-05)

**Full Changelog**: https://github.com/carferrer/pima-cfm/compare/2026.09.01...2026.09.02

# Versión 2026.09.01 (2026-09-05)

**Full Changelog**: https://github.com/carferrer/pima-cfm/commits/2026.09.01

# Versión 2026.08.14 (2026-08-14)

**Full Changelog**: https://github.com/carferrer/pima-cfm/compare/2026.08.13...2026.08.14

# Versión 2026.08.13 (2026-08-14)

**Full Changelog**: https://github.com/carferrer/pima-cfm/compare/2026.08.12...2026.08.13

# Versión 2026.08.12 (2026-08-14)

**Full Changelog**: https://github.com/carferrer/pima-cfm/compare/2026.08.11...2026.08.12

# Versión 2026.08.11 (2026-08-14)

**Full Changelog**: https://github.com/carferrer/pima-cfm/compare/2026.08.10...2026.08.11

# Versión 2026.08.10 (2026-08-14)

**Full Changelog**: https://github.com/carferrer/pima-cfm/compare/2026.08.09...2026.08.10

# Versión 2026.08.09 (2026-08-14)



# Versión 2026.08.08 (2026-08-14)

**Full Changelog**: https://github.com/carferrer/pima-cfm/compare/2026.08.07...2026.08.08

# Versión 2026.08.07 (2026-08-13)



# Versión 2026.08.06 (2026-08-13)



# Versión 2026.08.05 (2026-08-13)



../CHANGELOG.md

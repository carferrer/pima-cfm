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

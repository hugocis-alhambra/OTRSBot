# OTRS BOT — Asignador Inteligente de Tickets SOC

## Índice

1. [¿Qué es esto?](#qué-es-esto)
2. [Requisitos previos](#requisitos-previos)
3. [Instalación desde cero](#instalación-desde-cero)
4. [Arrancar el sistema](#arrancar-el-sistema)
5. [Parar el sistema](#parar-el-sistema)
6. [Acceder a la aplicación](#acceder-a-la-aplicación)
7. [Guía de uso: Páginas de la aplicación](#guía-de-uso-páginas-de-la-aplicación)
8. [Configuración del sistema](#configuración-del-sistema)
9. [Archivos importantes (qué NO tocar y qué SÍ)](#archivos-importantes)
10. [Credenciales y archivo .env](#credenciales-y-archivo-env)
11. [Cómo funciona la auto-asignación](#cómo-funciona-la-auto-asignación)
12. [Mantenimiento del día a día](#mantenimiento-del-día-a-día)
13. [Solución de problemas frecuentes](#solución-de-problemas-frecuentes)
14. [Actualizaciones y cambios de código](#actualizaciones-y-cambios-de-código)
15. [Referencia técnica (para desarrolladores)](#referencia-técnica)

---

## ¿Qué es esto?

OTRS BOT es una **aplicación web** que automatiza el reparto de tickets de la cola **Incidentes-SOC** en OTRS.

En resumen:
- **Lee** los tickets nuevos de OTRS cada 30 segundos (configurable).
- **Agrupa** alertas similares del mismo cliente.
- **Asigna** cada grupo al analista que menos carga tiene.
- **Notifica** por Microsoft Teams al analista asignado.
- **Guarda un historial** de todo lo que hace, consultable desde la propia web.

La aplicación corre dentro de un **contenedor Docker**, lo que significa que todo lo necesario está empaquetado y no depende de lo que haya instalado en el ordenador.

---

## Requisitos previos

Necesitas tener instalado en el servidor/PC donde va a correr:

| Software | ¿Cómo verificar que está instalado? | ¿Dónde descargarlo? |
|---|---|---|
| **Docker Desktop** (Windows/Mac) o **Docker Engine** (Linux) | Abre una terminal y escribe `docker --version` | [docker.com/get-docker](https://docs.docker.com/get-docker/) |
| **Docker Compose** (viene incluido en Docker Desktop) | `docker compose version` | Incluido en Docker Desktop |

> **Nota Windows**: Docker Desktop requiere tener habilitado WSL 2 (Windows Subsystem for Linux). El instalador de Docker Desktop te guía para activarlo.

Además, necesitas:
- Acceso a red hacia el servidor OTRS (para que la app pueda consultar/asignar tickets).
- Las **credenciales** de la API de OTRS (te las proporcionará el administrador de OTRS).
- (Opcional) Una URL de webhook de Microsoft Teams si quieres notificaciones.

---

## Instalación desde cero

### Paso 1: Copiar la carpeta del proyecto

Copia toda la carpeta `OTRS - BOT` al servidor/PC destino. Puedes copiarla donde quieras, por ejemplo:

```
C:\Scripts\OTRS - BOT\
```

### Paso 2: Crear el archivo de credenciales (.env)

Dentro de la carpeta del proyecto existe un archivo llamado `.env.example`. Debes crear una **copia** llamada `.env` (sin la palabra "example"):

**En Windows (PowerShell):**
```powershell
cd "C:\Scripts\OTRS - BOT"
Copy-Item .env.example .env
```

**En Linux/Mac:**
```bash
cd /ruta/al/proyecto/OTRS\ -\ BOT
cp .env.example .env
```

### Paso 3: Rellenar las credenciales

Abre el archivo `.env` con un editor de texto (Bloc de notas, Notepad++, VS Code, etc.) y rellena **todos** los campos. A continuación se explica cada uno:

```ini
# ── Conexión OTRS (LECTURA) ──
# URL del webservice "oneseq" que permite LEER tickets
OTRS_API_URL=https://otrs.alhambra-eidos.es/otrs/nph-genericinterface.pl/Webservice/oneseq
# Usuario y contraseña de la API de lectura
OTRS_API_USER=usuario_lectura@ejemplo.com
OTRS_API_PASSWORD=contraseña_lectura

# ── Conexión OTRS (ESCRITURA) ──
# URL del webservice "BDNOTIF" que permite MODIFICAR tickets
OTRS_API_WRITE_URL=https://otrs.alhambra-eidos.es/otrs/nph-genericinterface.pl/Webservice/BDNOTIF
# Usuario y contraseña de la API de escritura
OTRS_API_WRITE_USER=usuario_escritura@ejemplo.com
OTRS_API_WRITE_PASSWORD=contraseña_escritura

# ── Servidor web ──
# Puerto en el que se abre la aplicación (normalmente 5050)
WEB_PORT=5050
# No cambiar a menos que necesites depurar
FLASK_DEBUG=false

# ── Login de la web ──
# Usuario y contraseña para entrar a la interfaz web del bot
AUTH_USER=admin
AUTH_PASSWORD=pon_una_contraseña_segura
# Clave para cifrar las sesiones (pon cualquier texto largo y aleatorio)
SECRET_KEY=escribe-algo-largo-y-aleatorio-aqui-abc123xyz

# ── Microsoft Teams (opcional) ──
# Webhook para enviar notificaciones de asignación
TEAMS_WEBHOOK_URL=https://outlook.office.com/webhook/...
# Webhook para alertas de monitorización (tickets estancados, etc.)
TEAMS_MONITOR_URL=
# Webhook para avisos de configuración
TEAMS_SETUP_URL=

# ── VirusTotal (opcional) ──
# API key para consultas de reputación de IPs/hashes
VT_API_KEY=

# ── Email SMTP (opcional) ──
# Para enviar notificaciones por email
SMTP_SERVER=smtp.office365.com
SMTP_PORT=587
SMTP_USER=
SMTP_PASSWORD=
```

> **IMPORTANTE**: El archivo `.env` contiene contraseñas reales. **Nunca lo compartas ni lo subas a ningún repositorio.**

### Paso 4: Construir y arrancar

Abre una terminal (PowerShell en Windows, o terminal en Linux/Mac), navega a la carpeta del proyecto y ejecuta:

```powershell
cd "C:\Scripts\OTRS - BOT"
docker compose up -d --build
```

Esto hace lo siguiente:
1. **Construye** la imagen Docker (descarga Python, instala dependencias, empaqueta el código).
2. **Arranca** el contenedor en segundo plano (`-d` = detached/fondo).

La primera vez tardará unos minutos en descargar las dependencias. Las siguientes veces será mucho más rápido.

Si todo ha ido bien, verás algo como:
```
✔ Container otrs-bot  Started
```

---

## Arrancar el sistema

Si el sistema ya estaba instalado y solo quieres **encenderlo** (por ejemplo, tras reiniciar el PC):

```powershell
cd "C:\Scripts\OTRS - BOT"
docker compose up -d
```

Si has hecho cambios en el código y necesitas **reconstruir**:

```powershell
docker compose up -d --build
```

### Verificar que está corriendo

```powershell
docker compose ps
```

Deberías ver algo como:
```
NAME       STATUS          PORTS
otrs-bot   Up (healthy)    0.0.0.0:5050->5050/tcp
```

Si dice `(healthy)` está funcionando correctamente. Si dice `(unhealthy)` hay un problema (ver sección de [Solución de problemas](#solución-de-problemas-frecuentes)).

### Ver los logs del sistema en tiempo real

```powershell
docker compose logs -f
```

Esto muestra lo que está haciendo la aplicación en tiempo real. Para dejar de ver los logs pulsa `Ctrl+C` (el sistema sigue corriendo).

---

## Parar el sistema

Para **detener** el bot sin eliminarlo:

```powershell
cd "C:\Scripts\OTRS - BOT"
docker compose down
```

Si después quieres volver a arrancarlo, usa `docker compose up -d`.

---

## Acceder a la aplicación

1. Abre un navegador web (Chrome, Firefox, Edge).
2. Ve a: **http://localhost:5050** (si estás en el mismo PC) o **http://IP-DEL-SERVIDOR:5050** (si accedes desde otro PC de la red).
3. Introduce el usuario y contraseña que configuraste en `.env` (`AUTH_USER` y `AUTH_PASSWORD`).

---

## Guía de uso: Páginas de la aplicación

La aplicación tiene varias páginas accesibles desde el menú superior:

### Página principal (`/`) — Tickets y auto-asignación

Es la pantalla que ves al entrar. Aquí puedes:

- **Ver todos los tickets nuevos** (estado "new") de la cola Incidentes-SOC, en una tabla con paginación.
- **Filtrar tickets**: Escribir en la barra de búsqueda (filtra por título, número de ticket o cliente). También hay filtros por severidad (Critical, High, Medium, Low, Otro) con contadores.
- **Ordenar**: Haz clic en la cabecera de cualquier columna para ordenar.
- **Asignar manualmente**: Selecciona uno o varios tickets con los checkboxes, elige un analista del desplegable y pulsa "Asignar". Aparece un modal de confirmación.
- **Activar/desactivar auto-asignación**: El botón grande en la parte superior enciende o apaga el reparto automático. Cuando está activo, reparte los tickets automáticamente cada 30 segundos (configurable).

### Panel de analistas (`/analysts`)

Muestra una tarjeta por cada analista con:

- Sus tickets pendientes (pending) y las prioridades de cada uno.
- Barras de carga visual (verde = poco, naranja = medio, rojo = saturado).
- Tickets estancados (llevan más de X horas sin actividad).
- Métricas de resolución: cuántos tickets ha tratado hoy, descartados, tiempos de respuesta.

### Workspace (`/workspace`)

Espacio de trabajo individual del analista:

- Permite ver los tickets asignados a un analista específico.
- Se pueden leer los artículos/emails de cada ticket.
- Permite añadir notas internas.
- Permite resolver/descartar tickets usando plantillas predefinidas.
- Integración con Stellar Cyber (si se usa) y VirusTotal.

### Histórico (`/historico`)

Dashboard con el historial de todas las sesiones de auto-asignación:

- **Gráficas**: Actividad por hora y distribución por analista.
- **Navegación por fechas**: Árbol colapsable por año/mes/sesión.
- **Búsqueda**: Busca texto dentro de los logs.
- **Comparar sesiones**: Selecciona varias sesiones y compáralas en una gráfica.
- **Exportar CSV**: Descarga cualquier sesión como archivo CSV.
- **En directo**: Si la auto-asignación está activa, muestra la sesión actual en tiempo real con badge "EN DIRECTO".

### Contraste (`/contraste`)

Herramienta de búsqueda de tickets en OTRS por rango de fechas y otros criterios.

### Configuración (`/settings`)

Aquí se gestiona todo el sistema. Se explica en detalle en la siguiente sección.

---

## Configuración del sistema

Toda la configuración se hace desde la página **Configuración** (`/settings`) en el navegador. No necesitas editar archivos a mano. Los cambios se guardan automáticamente en el archivo `settings.json`.

### Analistas

- **Añadir analista**: Escribe el email del analista OTRS y selecciona su tier (N1, N2, N3 o N4).
- **Eliminar analista**: Pulsa la X junto al nombre.
- Los analistas N1 reciben más tickets; N4 es para escalaciones y recibe menos.

### Parámetros de auto-asignación

| Parámetro | Qué hace | Valor por defecto |
|---|---|---|
| Intervalo de ciclo | Cada cuántos segundos comprueba tickets nuevos | 30 |
| Inicio jornada | Hora a la que se activa (formato 24h) | 08:00 |
| Fin jornada L–J | Hora a la que se apaga lunes a jueves | 17:30 |
| Fin jornada viernes | Hora a la que se apaga los viernes | 14:00 |
| Cap de carga | Máximo de tickets que cuenta por analista para el balanceo | 5 |
| Cap diario | Máximo de tickets diarios por analista | 35 |
| Horas estancado | Tras cuántas horas sin actividad se marca un ticket como estancado | 4 |
| Penalización turno | Tickets virtuales que se suman a analistas con rol activo en el planning | 3 |
| Tickets por página | Cuántos tickets muestra la tabla principal | 150 |

### Días festivos

- Añade los días festivos del año (fecha + descripción). El sistema los trata como fines de semana: no asigna tickets esos días.
- Los festivos que ya han pasado aparecen atenuados.

### Vacaciones de analistas

- Añade periodos de vacaciones por analista (fecha inicio, fecha fin, descripción).
- Durante esos días, el analista queda excluido del reparto.
- No permite solapamiento de periodos.

### Planificación de turnos (Excel)

- **Ruta al archivo Excel**: Indica dónde está el archivo de planning (normalmente `planner/planner-2026.xlsx`).
- **Mapeo de nombres**: Asocia el nombre que aparece en el Excel con el email del analista en OTRS.
- **Detección automática**: El botón "Detectar nombres" intenta hacer el mapeo automáticamente.

### Plantillas de resolución

- Plantillas de texto predefinidas para resolver tickets rápidamente desde el Workspace.
- Algunas soportan campos dinámicos (como `{x}` para el número de conexiones bloqueadas).

---

## Archivos importantes

### Archivos que NO debes borrar ni modificar a mano (normalmente)

| Archivo | Qué contiene |
|---|---|
| `.env` | Credenciales y contraseñas. Solo editar si cambian las credenciales. |
| `settings.json` | Toda la configuración (analistas, parámetros, festivos, vacaciones, plantillas). Se edita desde la web, no a mano. |
| `daily_state.json` | Estado del día actual (qué tickets se han asignado a quién). Se resetea automáticamente cada día. |
| `reminders.json` | Recordatorios activos de tickets. Lo gestiona el sistema automáticamente. |

### Archivos que SÍ puedes necesitar tocar

| Archivo | Cuándo tocarlo |
|---|---|
| `.env` | Si cambian las credenciales de OTRS, Teams, o la contraseña de acceso a la web. |
| `planner/planner-2026.xlsx` | Si se actualiza el planning de turnos, sustituye este archivo por el nuevo. |
| `docker-compose.yml` | Solo si necesitas cambiar el puerto o la configuración del contenedor Docker (raro). |

### Carpetas

| Carpeta | Contenido |
|---|---|
| `historico/` | Logs de cada sesión de auto-asignación. Se organizan en `YYYY/MM-mes/`. Ejemplo: `historico/2026/03-marzo/06_0800-1730.log`. Puedes consultar estos logs desde la página de Histórico en la web — normalmente no necesitas abrirlos. |
| `planner/` | Archivo Excel del planning de turnos. |
| `tributes/` | Archivos de tributos (funcionalidad interna). |
| `templates/` | Plantillas HTML de la web. No tocar a menos que se modifique la interfaz. |
| `static/` | Archivos estáticos (CSS, JS, logos). No tocar normalmente. |
| `blueprints/` | Código Python de las rutas web. No tocar a menos que se modifique funcionalidad. |
| `services/` | Código Python de la lógica de negocio. No tocar a menos que se modifique funcionalidad. |

---

## Credenciales y archivo .env

El archivo `.env` contiene **todas las credenciales** del sistema. Está en la raíz de la carpeta del proyecto y **nunca debe compartirse**.

### Variables obligatorias (el sistema NO arranca sin ellas)

| Variable | Descripción |
|---|---|
| `OTRS_API_URL` | URL del webservice OTRS de lectura |
| `OTRS_API_USER` | Usuario de la API OTRS de lectura |
| `OTRS_API_PASSWORD` | Contraseña de la API OTRS de lectura |
| `OTRS_API_WRITE_URL` | URL del webservice OTRS de escritura |
| `OTRS_API_WRITE_USER` | Usuario de la API OTRS de escritura |
| `OTRS_API_WRITE_PASSWORD` | Contraseña de la API OTRS de escritura |
| `AUTH_USER` | Usuario para entrar a la web del bot |
| `AUTH_PASSWORD` | Contraseña para entrar a la web del bot |
| `SECRET_KEY` | Clave secreta para sesiones (texto largo aleatorio) |

### Variables opcionales

| Variable | Descripción |
|---|---|
| `WEB_PORT` | Puerto web (default: 5050) |
| `FLASK_DEBUG` | Modo debug (default: false). No activar en producción. |
| `TEAMS_WEBHOOK_URL` | Webhook de Teams para notificaciones de asignación |
| `TEAMS_MONITOR_URL` | Webhook de Teams para alertas de monitorización |
| `TEAMS_SETUP_URL` | Webhook de Teams para avisos de configuración |
| `VT_API_KEY` | API key de VirusTotal |
| `SMTP_SERVER` | Servidor SMTP para emails |
| `SMTP_PORT` | Puerto SMTP (default: 587) |
| `SMTP_USER` | Usuario SMTP |
| `SMTP_PASSWORD` | Contraseña SMTP |

### Si necesitas cambiar credenciales

1. Abre `.env` con un editor de texto.
2. Cambia el valor necesario.
3. Reinicia el contenedor:
   ```powershell
   cd "C:\Scripts\OTRS - BOT"
   docker compose down
   docker compose up -d
   ```

---

## Cómo funciona la auto-asignación

Cuando activas la auto-asignación (botón en la página principal), el sistema hace lo siguiente **en bucle**, cada 30 segundos por defecto:

```
1. ¿Estamos en horario laboral?
   → Comprueba el día (L-V), la hora (08:00-17:30 / 14:00 viernes)
     y si es festivo.
   → Si NO es horario laboral: se apaga solo, guarda el log
     de la sesión y muestra "Bloqueado hasta [próximo día hábil]".

2. Busca TODOS los tickets nuevos en la cola Incidentes-SOC.

3. Agrupa las alertas similares.
   → Ejemplo: 6 tickets de "IPS Inbound Attack 192.168.x.x"
     del mismo cliente se convierten en 1 grupo.

4. Ordena los grupos por severidad:
   Critical > High > Medium > Low > Otro.
   Los más graves se asignan primero.

5. Consulta la carga REAL de cada analista.
   → Cuenta cuántos tickets "pending" tiene cada uno en OTRS.

6. Para cada grupo de tickets:
   → Elige al analista con MENOS carga.
   → Le asigna todos los tickets del grupo.
   → Envía notificación a Teams con @mención.

7. Avisa si algún analista tiene tickets estancados
   (más de 4 horas sin actividad).
```

### ¿Por qué agrupa las alertas?

Si llegan 10 alertas iguales del mismo cliente, no tiene sentido repartirlas entre 10 analistas. El sistema detecta que son la misma alerta (aunque tengan IPs o timestamps diferentes en el título) y las manda todas juntas al mismo analista.

### ¿Qué pasa cuando el analista tiene muchos tickets?

El parámetro **Cap de carga** (por defecto: 5) sirve para que si un analista acumula muchos tickets sin resolver, el sistema lo "topa" y sigue repartiéndole — no puede "salvarse" acumulando.

### ¿Y los turnos AM/PM?

Si se configura el planning de turnos (archivo Excel), el sistema tiene en cuenta quién está en rol de Checklist, Alert Monitoring u OTRS. Los analistas con un rol activo reciben una penalización en la carga para que les lleguen menos tickets durante ese turno.

---

## Mantenimiento del día a día

### Actividades habituales

| Tarea | Frecuencia | Cómo hacerlo |
|---|---|---|
| Verificar que el bot está corriendo | Diaria | Abrir http://localhost:5050 o ejecutar `docker compose ps` |
| Activar la auto-asignación | Diaria (si no queda activa) | Botón en la página principal. Normalmente se activa sola en horario laboral. |
| Añadir/quitar analistas | Cuando haya cambios | Página de Configuración → Analistas |
| Actualizar días festivos | Anual o cuando sea necesario | Página de Configuración → Festivos |
| Registrar vacaciones | Cuando se sepan | Página de Configuración → Vacaciones |
| Actualizar el planning de turnos | Cuando se reciba nuevo planning | Sustituir el archivo `planner/planner-2026.xlsx` y actualizar la ruta en Configuración si cambia el nombre |
| Revisar el histórico | Cuando sea necesario | Página de Histórico |

### Verificación rápida de salud

Desde la página principal hay un indicador de "Health Check" que muestra si la conexión con OTRS está funcionando. Si aparece en rojo, revisa:
- Que el servidor OTRS esté accesible desde el PC donde corre el bot.
- Que las credenciales en `.env` sean correctas.

### Logs del contenedor

Si algo no funciona, los logs del contenedor son el primer sitio donde mirar:

```powershell
# Ver los últimos 100 mensajes
docker compose logs --tail 100

# Ver en tiempo real
docker compose logs -f

# Ver solo errores
docker compose logs | Select-String "ERROR"
```

---

## Solución de problemas frecuentes

### El contenedor no arranca / aparece error al hacer `docker compose up`

**Causa probable**: Falta alguna variable obligatoria en `.env` o tiene un valor vacío.

**Solución**: Abre `.env` y verifica que todas las variables obligatorias tengan valor (ver [Credenciales y archivo .env](#credenciales-y-archivo-env)). Después reinicia:
```powershell
docker compose down
docker compose up -d
```

---

### La web no carga / "No se puede acceder al sitio"

**Posibles causas**:
1. El contenedor no está corriendo → ejecuta `docker compose ps` para verificar.
2. El puerto está bloqueado por el firewall → asegúrate de que el puerto 5050 (o el que hayas configurado) está abierto.
3. Estás accediendo con la IP equivocada → usa `localhost` si estás en el mismo PC, o la IP del servidor si accedes desde otro.

---

### "No autorizado" / No deja hacer login

**Causa**: Las credenciales de login no coinciden con las del `.env`.

**Solución**: Verifica que estás usando el `AUTH_USER` y `AUTH_PASSWORD` que hay en `.env`. Si las cambias, reinicia el contenedor.

---

### No aparecen tickets / La tabla está vacía

**Posibles causas**:
1. No hay tickets nuevos en la cola Incidentes-SOC → verifica en OTRS directamente.
2. El "Health Check" está en rojo → problema de conexión con OTRS. Revisa credenciales y conectividad de red.
3. El servidor OTRS no responde → espera e intenta de nuevo, o contacta al administrador de OTRS.

---

### La auto-asignación se desactiva sola

**Es el comportamiento normal** fuera de horario laboral. El sistema se apaga automáticamente:
- Lunes a jueves a las 17:30
- Viernes a las 14:00
- Fines de semana y festivos

Muestra un banner indicando cuándo se reactivará.

---

### Teams no recibe notificaciones

1. Verifica que `TEAMS_WEBHOOK_URL` en `.env` tiene un valor válido.
2. Comprueba que el webhook de Teams sigue activo (los webhooks pueden caducar o ser eliminados).
3. Mira los logs del contenedor: si hay errores al enviar a Teams, aparecerán ahí.

---

### El bot asigna tickets a un analista que está de vacaciones

Verifica en **Configuración → Vacaciones** que el periodo de vacaciones está bien registrado (fechas correctas y email del analista correcto).

---

### Quiero reiniciar el estado diario (contadores a cero)

Los contadores se resetean **automáticamente** cada día a medianoche. Si necesitas forzar un reset, para el contenedor, edita `daily_state.json` y cambia `daily_date` a una fecha pasada, y vuelve a arrancar:

```powershell
docker compose down
# Edita daily_state.json
docker compose up -d
```

---

### Después de un reinicio del PC, ¿el bot arranca solo?

**Sí**, gracias a la política `restart: unless-stopped` en la configuración de Docker. Mientras Docker Desktop esté corriendo, el contenedor se reinicia automáticamente.

> **Windows**: Asegúrate de que Docker Desktop esté configurado para arrancar con Windows (Configuración de Docker Desktop → General → "Start Docker Desktop when you log in").

---

### Quiero cambiar el puerto de la aplicación

1. Edita `.env` y cambia `WEB_PORT` al puerto que quieras.
2. Reinicia:
   ```powershell
   docker compose down
   docker compose up -d
   ```
3. Accede con el nuevo puerto: `http://localhost:NUEVO_PUERTO`.

---

## Actualizaciones y cambios de código

Si recibes una actualización del código (nuevos archivos o cambios en los existentes):

1. **Copia los archivos nuevos/modificados** a la carpeta del proyecto, reemplazando los existentes.
2. **Reconstruye y reinicia** el contenedor:
   ```powershell
   cd "C:\Scripts\OTRS - BOT"
   docker compose up -d --build
   ```

> **IMPORTANTE**: Nunca borres `.env`, `settings.json`, `daily_state.json`, `reminders.json` ni la carpeta `historico/` al actualizar. Contienen tus datos y configuración.

Si estás usando Git:
```powershell
cd "C:\Scripts\OTRS - BOT"
git pull
docker compose up -d --build
```

---

## Referencia técnica

> Esta sección es para **desarrolladores** o personas con conocimientos técnicos que necesiten modificar el código.

### Estructura del proyecto

```
OTRS - BOT/
├── .env                  → Credenciales (NO subir a repositorios)
├── .env.example          → Plantilla de credenciales
├── app.py                → Punto de entrada Flask: middleware, CSRF, registro de blueprints
├── config.py             → Carga de variables de entorno desde .env
├── ticket_ops.py         → Fachada de operaciones OTRS (búsqueda, asignación, notas, resolución)
├── schedule.py           → Parser del planning Excel de turnos (openpyxl)
├── stellar_api.py        → Cliente de la API de Stellar Cyber
├── tribute.py            → Funcionalidad de tributos
├── tests.py              → Tests del proyecto
├── settings.json         → Persistencia de configuración (JSON)
├── daily_state.json      → Estado diario de asignaciones
├── reminders.json        → Recordatorios automáticos activos
├── requirements.txt      → Dependencias Python
├── Dockerfile            → Imagen Docker multi-stage (python:3.12-slim)
├── docker-compose.yml    → Orquestación del contenedor
│
├── blueprints/           → Módulos de rutas Flask (Blueprint)
│   ├── auth.py           → Login/logout (/login, /logout, /healthz)
│   ├── dashboard.py      → Página principal, auto-assign, streaming (/, /analysts, /api/...)
│   ├── historico.py      → Histórico de sesiones (/historico, /api/historico/...)
│   ├── workspace.py      → Workspace del analista (/workspace, /api/workspace/...)
│   ├── stellar.py        → Integración Stellar Cyber (/api/workspace/stellar/...)
│   ├── contraste.py      → Búsqueda avanzada (/contraste, /api/contraste/...)
│   └── settings_bp.py    → Configuración (/settings, /api/settings/...)
│
├── services/             → Lógica de negocio compartida
│   ├── auth.py           → Decorador require_login
│   ├── auto_assign.py    → Hilo de auto-asignación, algoritmo de selección, logs de sesión
│   ├── cache.py          → Cache TTL en memoria
│   ├── metrics.py        → Cálculo de carga, métricas de resolución, monitorización
│   ├── notifications.py  → Webhooks de Teams + emails SMTP
│   ├── otrs_client.py    → Cliente HTTP OTRS (sesiones, autenticación, búsqueda, detalle)
│   ├── reminders.py      → Sistema de recordatorios automáticos (24h business hours)
│   ├── schedule_service.py → Servicio de parsing y cache del planning Excel
│   ├── settings_service.py → CRUD de settings.json (analistas, config, festivos, vacaciones)
│   ├── state.py          → Estado global de auto-asignación (locks, persistencia diaria)
│   ├── stellar_client.py → Factory/singleton del cliente Stellar
│   ├── ticket_format.py  → Formateo de datos de ticket (nombres de clientes, normalización)
│   ├── ticket_utils.py   → Detección de severidad, normalización de alertas, agrupación
│   └── time_utils.py     → Cálculos de horario laboral, horas laborables, festivos
│
├── templates/            → HTML (Jinja2)
│   ├── index.html        → Página principal (tabla de tickets + auto-assign)
│   ├── analysts.html     → Panel de analistas (tarjetas + métricas)
│   ├── workspace.html    → Workspace del analista
│   ├── historico.html    → Dashboard histórico (Chart.js + SSE)
│   ├── contraste.html    → Búsqueda avanzada
│   ├── settings.html     → Página de configuración
│   ├── login.html        → Login
│   └── result.html       → Resultado de asignación manual
│
├── static/               → CSS, JS, imágenes
│   ├── style.css         → Estilos globales
│   └── csrf.js           → Helper CSRF para peticiones AJAX
│
├── historico/            → Logs de sesiones (auto-generado)
│   └── YYYY/MM-mes/     → Organizados por año/mes
│
└── planner/              → Planning de turnos Excel
    └── planner-2026.xlsx
```

### Arquitectura

- **Framework**: Flask 3.x con Blueprints para modularización.
- **Contenedor**: Docker multi-stage con `python:3.12-slim`. Corre con usuario no-root.
- **Hilos de fondo**: Dos hilos daemon arrancados al importar `services.auto_assign` y `services.reminders`.
- **Estado**: `threading.Lock` para acceso concurrente a `settings.json` y `daily_state.json`.
- **Cache**: TTL cache in-memory para reducir llamadas a la API de OTRS.
- **Streaming**: Server-Sent Events (SSE) para log en directo en el histórico.

### API REST de OTRS

El bot usa dos webservices OTRS GenericInterface:

| Webservice | Uso | Operaciones principales |
|---|---|---|
| **oneseq** | Lectura | `GET /TicketSearch/_` (búsqueda), `GET /TicketGet/{id}` (detalle+artículos) |
| **BDNOTIF** | Escritura | `PATCH /UpdateTicket` (asignar, cambiar estado), `POST /NewTicket` |

Notas:
- `TicketSearch` requiere un path param dummy (`/_`) para evitar error 500 en OTRS.
- `TicketGet` acepta múltiples IDs separados por coma. `AllArticles=1` incluye artículos.
- `UpdateTicket` usa PATCH con TicketID en el body JSON.
- `PendingTime` va **dentro** de `Ticket`: `{"Ticket": {"PendingTime": {"Diff": 1440}}}`.

### Endpoints API internos

#### Control
| Endpoint | Método | Descripción |
|---|---|---|
| `/api/auto-assign` | POST | Activar/desactivar auto-asignación |
| `/api/health-check` | GET | Verificar conectividad OTRS |
| `/api/states` | GET | Listar estados disponibles en OTRS |
| `/api/resolution-metrics` | GET | Métricas de resolución por analista |

#### Configuración
| Endpoint | Método | Descripción |
|---|---|---|
| `/api/settings/analysts` | POST/DELETE | Añadir/eliminar analista |
| `/api/settings/config` | POST | Actualizar parámetros |
| `/api/settings/vacations` | POST/DELETE | Gestionar vacaciones |
| `/api/settings/holidays` | POST/DELETE | Gestionar festivos |
| `/api/settings/schedule` | POST | Configuración del planning Excel |

#### Histórico
| Endpoint | Método | Descripción |
|---|---|---|
| `/api/historico/summary` | GET | Estadísticas globales |
| `/api/historico/log` | GET | Contenido de una sesión |
| `/api/historico/compare` | GET | Comparar múltiples sesiones |
| `/api/historico/export` | GET | Exportar sesión a CSV |

#### Streaming (SSE)
| Endpoint | Método | Descripción |
|---|---|---|
| `/api/stream/auto-log` | GET | Log auto-asignación en tiempo real |
| `/api/stream/historico-live` | GET | Sesión activa en directo |

#### Planificación
| Endpoint | Método | Descripción |
|---|---|---|
| `/api/schedule` | GET | Planning de turnos actual |
| `/api/schedule/detect-names` | POST | Auto-detectar mapeo nombres→emails |

### Dependencias Python

```
flask>=3.0,<4.0
flask-wtf>=1.2,<2.0
requests>=2.31,<3.0
python-dotenv>=1.0,<2.0
openpyxl>=3.1,<4.0
gunicorn>=22.0,<24.0
gevent>=24.0,<25.0
Pillow>=10.0,<13.0
```

# OTRS BOT — Asignador Inteligente de Tickets SOC

Servicio web local (Flask) para la gestión y asignación automática de tickets OTRS en la cola **Incidentes-SOC**. Conecta directamente con la API REST de OTRS (GenericInterface) — sin acceso a base de datos.

Incluye notificaciones por Teams, histórico de sesiones con dashboard analítico, integración con planificación Excel de turnos y persistencia de estado diario.

---

## Características

### Asignación manual
- Tabla de tickets en estado **new** con paginación configurable (25–500).
- Selección múltiple + asignación bulk a cualquier analista disponible.
- Confirmación visual mediante modal antes de asignar.
- Estado resultante: `pending reminder` con PendingTime de 24h.

### Auto-asignación inteligente
- **Agrupación**: Detecta alertas similares del mismo cliente (normaliza IPs, hashes, timestamps del título) y las agrupa como un solo bloque para un analista.
- **Priorización por severidad**: Critical → High → Medium → Low → Otro. Asigna primero los grupos más críticos.
- **Balanceo por carga real**: Consulta los tickets pending de cada analista en OTRS y asigna al que menos tiene. No es round-robin ciego.
- **Scoring por tier**: Soporta analistas N1/N2/N3/N4. La carga se pondera según el tier del analista.
- **Anti-abuse**: Cap de carga efectiva (`MAX_LOAD_CAP`). Si alguien acumula tickets sin resolver, el sistema le sigue asignando. Detecta tickets estancados (sin actividad del agente > `STALE_HOURS` horas en horario laboral) y genera alertas.
- **Bulk por ciclo**: Cada N segundos (configurable) reparte TODOS los tickets pendientes de una vez, no uno a uno.
- **Turnos AM/PM**: Asignaciones AM (08:00–14:00) y PM (14:00–fin jornada). Checklist automático (08:00–09:00).
- **Horario laboral**: L–J 8:00–17:30 | V 8:00–14:00 | Sáb–Dom desactivado.
- **Auto-parada por fin de horario**: Cuando termina la jornada, se desactiva automáticamente, guarda el histórico de la sesión y muestra un bloqueo indicando el próximo día laborable.
- **Días festivos**: Los días festivos configurados se tratan como fines de semana.
- **Vacaciones de analistas**: Periodos de vacaciones por analista. El sistema solo reparte entre analistas disponibles.
- **Shutdown hook**: `atexit` cierra la sesión de log limpiamente al salir del proceso.

### Notificaciones Microsoft Teams
- **Webhook con Adaptive Cards v1.4**: Notificaciones enriquecidas por cada asignación.
- **Código de color**: Rojo para Critical/High, naranja para el resto.
- **Detalle por ticket**: Número con enlace directo a OTRS + título truncado.
- **@Mención al analista**: Usa `msteams.entities` para mencionar al analista asignado.
- **Información contextual**: Cliente (nombre de organización OTRS), hora de asignación, tickets pendientes del analista.
- **Botón de acción**: "Abrir en OTRS" abre directamente la cola en el navegador.

### Filtrado y ordenación
- Filtro de texto libre (título, número, cliente).
- Filtro por severidad: **Critical** / **High** / **Medium** / **Low** / **Otro** con contadores.
- Ordenación por columnas: ID, N.º Ticket, Título, Owner, Cliente, Fecha (click en cabecera).

### Panel de analistas
- Tarjetas por analista con sus tickets pending y prioridades.
- Modal detalle ampliado con badges de prioridad, contadores y enlaces directos a OTRS.
- **Monitorización de carga**: barras de carga visual (verde/naranja/rojo), etiquetas de tickets estancados, métricas resumen (media, min, max, desviación).
- **Métricas de resolución**: Tickets tratados, descartados y tiempos de respuesta por analista.

### Histórico de sesiones
- **Dashboard analítico**: Gráficas de actividad por hora (line chart) y distribución por analista (horizontal bar) usando Chart.js.
- **Navegación por fechas**: Árbol colapsable año/mes/sesión con carga AJAX.
- **Búsqueda y filtro**: Búsqueda de texto libre con resaltado + filtro por severidad (Asignaciones/Avisos/Ciclos).
- **Modo comparar**: Selección múltiple de sesiones con gráfica comparativa agrupada.
- **Exportación CSV**: Descarga de cualquier sesión en formato CSV.
- **Streaming en directo**: SSE (Server-Sent Events) con badge "EN DIRECTO" para la sesión activa.
- **Navegación por teclado**: Flechas ↑↓ para navegar entre sesiones.
- **Stats por sesión**: Badges de severidad, barras de analista, gráfica horaria.

### Planificación de turnos (Excel)
- **Integración con Excel**: Lee el planning de turnos desde un archivo `.xlsx` (openpyxl).
- **Detección automática de nombres**: Mapeo automático nombre corto → email del analista (`name_map`).
- **Configuración desde UI**: Ruta al archivo Excel y mapeo de nombres editables en `/settings`.

### Configuración
- CRUD de analistas (añadir/eliminar) con persistencia en `settings.json`.
- **Parámetros de auto-asignación editables desde la UI**: horarios (inicio, fin L–J, fin viernes), intervalo de ciclo, cap de carga, horas estancado, tickets por página.
- **Gestión de días festivos**: CRUD de festivos con fecha y descripción. Los festivos pasados aparecen atenuados.
- **Gestión de vacaciones**: CRUD de periodos de vacaciones por analista con validación de solapamiento.
- **Planificación de turnos**: Configuración del archivo Excel y mapeo de nombres.
- Info de conexión API y health check visible.
- Credenciales seguras en `.env` (nunca hardcoded).
- `threading.Lock` para acceso concurrente a `settings.json`.

### Persistencia de estado
- **`daily_state.json`**: Guarda el estado diario (tickets asignados, contadores) para sobrevivir reinicios.
- **`settings.json`**: Analistas, parámetros, festivos, vacaciones, mapeo de nombres, planificación.
- **Logs de sesión**: `historico/YYYY/MM-mes/DD_HHmm-HHmm.log` — un archivo por sesión de auto-asignación.

---

## Requisitos

- Python 3.14+
- Acceso a la API REST de OTRS (GenericInterface)
- Webhook de Microsoft Teams (opcional, para notificaciones)

```bash
pip install -r requirements.txt
```

Dependencias: `flask>=3.0`, `requests>=2.31`, `python-dotenv>=1.0`, `openpyxl>=3.1`

---

## Configuración

1. Copia `.env.example` como `.env`:
   ```bash
   cp .env.example .env
   ```

2. Rellena las credenciales en `.env`:
   ```ini
   # Webservice "oneseq" — lectura (TicketSearch, TicketGet)
   OTRS_API_URL=https://otrs.example.com/otrs/nph-genericinterface.pl/Webservice/oneseq
   OTRS_API_USER=user@example.com
   OTRS_API_PASSWORD=tu_password

   # Webservice "BDNOTIF" — escritura (UpdateTicket, NewTicket)
   OTRS_API_WRITE_URL=https://otrs.example.com/otrs/nph-genericinterface.pl/Webservice/BDNOTIF
   OTRS_API_WRITE_USER=write_user@example.com
   OTRS_API_WRITE_PASSWORD=tu_password

   # Microsoft Teams (Incoming Webhook)
   TEAMS_WEBHOOK_URL=https://outlook.office.com/webhook/...

   # Servidor web
   WEB_PORT=5050
   FLASK_DEBUG=false
   ```

---

## Ejecución

```bash
cd "OTRS - BOT"
python app.py
```

Abre `http://localhost:5050` en el navegador.

---

## Estructura del proyecto

```
OTRS - BOT/
├── .env                 → Credenciales (no se commitea)
├── .env.example         → Plantilla de credenciales
├── config.py            → Carga de configuración desde .env
├── db.py                → Capa de acceso a la API REST de OTRS
├── app.py               → Servidor Flask, rutas, lógica de auto-asignación
├── schedule.py          → Parser de planificación Excel de turnos
├── settings.json        → Persistencia de analistas, config, festivos y vacaciones
├── daily_state.json     → Estado diario (sobrevive reinicios)
├── requirements.txt     → Dependencias Python
├── planner/
│   └── planner-2026.xlsx → Planning de turnos Excel
├── historico/           → Logs de sesiones de auto-asignación
│   └── YYYY/MM-mes/    → Organizados por año/mes
├── static/
│   ├── logo.png         → Logo de la cabecera
│   └── logo.ico         → Favicon
└── templates/
    ├── index.html       → Página principal (tabla + filtros + auto-assign)
    ├── analysts.html    → Panel de analistas (tarjetas + monitorización)
    ├── historico.html   → Dashboard histórico (charts + comparar + SSE)
    ├── settings.html    → Configuración (analistas, parámetros, festivos, vacaciones)
    └── result.html      → Resultado de asignación manual
```

---

## Arquitectura API

El bot utiliza dos webservices OTRS GenericInterface:

| Webservice | Uso | Operaciones |
|---|---|---|
| **oneseq** | Lectura | `GET /TicketSearch/_` (búsqueda), `GET /TicketGet/{id}` (detalle con artículos) |
| **BDNOTIF** | Escritura | `PATCH /UpdateTicket` (asignar/cambiar estado), `POST /NewTicket` |

### Notas técnicas
- `TicketSearch` requiere un path param dummy (`/_`) para evitar error 500.
- `TicketGet` acepta múltiples IDs separados por coma. Con `AllArticles=1` devuelve artículos para detección de actividad.
- `UpdateTicket` usa **PATCH** con TicketID en el body JSON.
- `PendingTime` debe ir **dentro** del objeto `Ticket`, no fuera: `{"Ticket": {"PendingTime": {"Diff": 1440}}}`.
- El campo `Organization` de OTRS se usa para obtener el nombre legible del cliente (en lugar de CustomerID).

---

## Constantes configurables

Todos los parámetros son editables desde la página de **Configuración** (`/settings`):

| Parámetro | Valor por defecto | Descripción |
|---|---|---|
| `AUTO_CHECK_INTERVAL` | `30` | Segundos entre ciclos de auto-asignación |
| `WORK_START` | `08:00` | Inicio horario laboral |
| `WORK_END` | `17:30` | Fin horario laboral (L–J) |
| `WORK_END_FRI` | `14:00` | Fin horario laboral (viernes) |
| `MAX_LOAD_CAP` | `15` | Cap de carga efectiva anti-abuse |
| `STALE_HOURS` | `4` | Horas sin actividad del agente para considerar ticket estancado |
| `PER_PAGE` | `150` | Tickets por página por defecto |

---

## Lógica de auto-asignación

```
Cada N segundos:
  1. ¿Estamos en horario laboral? (comprueba weekday, festivos y rango horario)
     - Si no → auto-desactivar, guardar histórico, mostrar "Bloqueado hasta {día} a las {hora}"
  2. Obtener TODOS los tickets en estado "new" (hasta 500)
  3. Agrupar por (cliente + patrón de alerta normalizado)
  4. Ordenar grupos por severidad: Critical > High > Medium > Low > Other
  5. Consultar carga REAL de cada analista disponible (tickets pending en OTRS)
  6. Para cada grupo:
     - Elegir al analista con MENOR carga efectiva (capped a MAX_LOAD_CAP)
     - Asignar TODO el grupo de tickets a ese analista
     - Enviar notificación Teams con @mención y detalle de tickets
     - Actualizar carga local para el siguiente grupo
  7. Alertar si hay analistas con tickets estancados (> STALE_HOURS sin actividad)
```

### Agrupación de alertas
El título se normaliza eliminando:
- Direcciones IP (`192.168.1.1`)
- Direcciones MAC
- Hashes (MD5/SHA)
- Timestamps (`2026-02-23 08:00:00`)
- Números largos (IDs)

Así, 6 tickets de "IPS Inbound Attack 192.168.1.x → 10.0.0.x" del mismo cliente se agrupan como 1 bloque y se asignan juntos al mismo analista.

### Detección de tickets estancados
Se analiza la **última actividad del agente** (artículos de tipo agente/sistema) en lugar de la fecha de creación del ticket. El cálculo de horas solo cuenta **horas laborables** (excluye noches, fines de semana y festivos).

### Anti-abuse
- **Cap de carga**: La carga efectiva se topa en `MAX_LOAD_CAP`. Si alguien tiene 25 tickets sin resolver, su carga efectiva es 15, igual que alguien con 15. Resultado: le siguen llegando tickets, no puede "escapar" acumulando.
- **Alertas de estancamiento**: Se notifica en el log y panel de monitorización cuando un analista tiene tickets sin actividad.

### Días festivos
Los días festivos se gestionan desde **Configuración** (`/settings`) y se persisten en `settings.json` → clave `holidays`.

Formato en `settings.json`:
```json
{
  "holidays": [
    {"date": "2026-01-01", "label": "Año Nuevo"},
    {"date": "2026-01-06", "label": "Reyes"},
    {"date": "2026-05-01", "label": "Día del Trabajador"},
    {"date": "2026-12-25", "label": "Navidad"}
  ]
}
```

### Vacaciones de analistas
Periodos de vacaciones por analista, gestionados desde **Configuración** (`/settings`).

Formato en `settings.json`:
```json
{
  "vacations": {
    "luis.ramos@oneseq.es": [
      {"start": "2026-03-15", "end": "2026-03-22", "label": "Semana Santa"}
    ]
  }
}
```

Comportamiento:
- `get_available_analysts()` filtra los analistas de vacaciones.
- Si todos están de vacaciones, se registra en el log.
- Validación de solapamiento de periodos.
- Periodos activos/futuros con badge verde/azul; pasados atenuados.

### Auto-parada por fin de horario
1. Se desactiva automáticamente (`enabled = False`).
2. Se guarda el histórico en `historico/YYYY/MM-mes/DD_HHmm-HHmm.log`.
3. Banner de bloqueo hasta el próximo día laborable no festivo.
4. Al reactivar manualmente, se inicia una nueva sesión.

---

## Páginas

| Ruta | Descripción |
|---|---|
| `/` | Página principal — tabla de tickets, filtros, auto-asignación |
| `/analysts` | Panel de analistas — tarjetas de carga, monitorización, métricas |
| `/historico` | Dashboard histórico — charts, comparar, buscar, exportar, SSE en directo |
| `/settings` | Configuración — analistas, parámetros, festivos, vacaciones, turnos |

---

## API interna

### Control
| Endpoint | Método | Descripción |
|---|---|---|
| `/api/auto-assign` | POST | Activar/desactivar auto-asignación |
| `/api/health-check` | GET | Verificar conectividad con la API de OTRS |
| `/api/states` | GET | Listar estados disponibles en OTRS |
| `/api/resolution-metrics` | GET | Métricas de resolución por analista |

### Configuración
| Endpoint | Método | Descripción |
|---|---|---|
| `/api/settings/analysts` | POST | Añadir analista |
| `/api/settings/analysts` | DELETE | Eliminar analista |
| `/api/settings/config` | POST | Actualizar parámetros de configuración |
| `/api/settings/vacations` | POST | Añadir periodo de vacaciones |
| `/api/settings/vacations` | DELETE | Eliminar periodo de vacaciones |
| `/api/settings/holidays` | POST | Añadir día festivo |
| `/api/settings/holidays` | DELETE | Eliminar día festivo |
| `/api/settings/schedule` | POST | Actualizar configuración de planificación Excel |

### Histórico
| Endpoint | Método | Descripción |
|---|---|---|
| `/api/historico/summary` | GET | Dashboard con estadísticas globales |
| `/api/historico/log` | GET | Contenido de una sesión de log |
| `/api/historico/compare` | GET | Datos comparativos de múltiples sesiones |
| `/api/historico/export` | GET | Exportar sesión en formato CSV |

### Streaming (SSE)
| Endpoint | Método | Descripción |
|---|---|---|
| `/api/stream/auto-log` | GET | Log de auto-asignación en tiempo real |
| `/api/stream/historico-live` | GET | Sesión activa de histórico en directo |

### Planificación
| Endpoint | Método | Descripción |
|---|---|---|
| `/api/schedule` | GET | Obtener planning de turnos actual |
| `/api/schedule/detect-names` | POST | Auto-detectar nombres del Excel y generar mapeo |

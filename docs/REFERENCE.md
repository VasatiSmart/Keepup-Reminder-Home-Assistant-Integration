# KeepUp Reminders INTEGRATION - Complete Documentation

## Table of Contents
1. [Overview](#overview)
2. [Architecture](#architecture)
3. [File Structure](#file-structure)
4. [Installation & Configuration](#installation--configuration)
5. [Platforms](#platforms)
6. [Services](#services)
7. [Events](#events)
8. [Configuration Flow](#configuration-flow)
9. [Data Flow](#data-flow)
10. [Development Guide](#development-guide)
11. [Troubleshooting](#troubleshooting)

---

## Overview

The KeepUp Reminders INTEGRATION is a comprehensive Home Assistant integration that connects to the KeepUp Reminders ADDON backend. It provides multiple platforms and services for seamless integration with Home Assistant automations, dashboards, and voice assistants.

### Key Features
- **Multi-Platform Support**: Calendar, Sensor, Todo, and Button platforms
- **Event-Driven Architecture**: Real-time updates via Home Assistant events
- **Service Integration**: Rich set of services for automation and scripting
- **Natural Language Processing**: Direct integration with the backend parser
- **Person & Tag-Based Organization**: Separate entities for each person and tag
- **Random Reminder Lists**: Dynamic todo lists with randomized content
- **Real-Time Updates**: Coordinated data updates every 30 seconds

### Supported Platforms
- **Calendar**: Person and tag-based calendar entities
- **Sensor**: System-wide and entity-specific statistics
- **Todo**: Interactive todo lists for each person and tag
- **Button**: Refresh buttons for random reminder lists

---

## Architecture

### High-Level Architecture
```
┌─────────────────┐    ┌─────────────────┐    ┌─────────────────┐
│   Home Assistant│    │   Integration   │    │   ADDON Backend │
│   Core/Events   │◄──►│   (INTEGRATION) │◄──►│   (FastAPI)     │
└─────────────────┘    └─────────────────┘    └─────────────────┘
                              │
                              ▼
                       ┌─────────────────┐
                       │   Platforms     │
                       │ Calendar/Sensor │
                       │ Todo/Button     │
                       └─────────────────┘
```

### Component Breakdown

1. **Integration Core** (`__init__.py`): Main integration setup and service registration
2. **Configuration Flow** (`config_flow.py`): User-friendly setup process
3. **Platform Modules**: Individual platform implementations
4. **Service Definitions** (`services.yaml`): Service schemas and documentation
5. **Event Handlers**: Real-time event processing

### Data Flow
1. User configures integration with ADDON URL
2. Integration fetches initial data from backend
3. Platforms create entities based on backend data
4. Coordinators maintain real-time data synchronization
5. Events fire for real-time updates and automation triggers

---

## File Structure

```
custom_components/keepup_reminder/
├── __init__.py              # Main integration setup and services
├── config_flow.py           # Configuration flow and options
├── manifest.json            # Integration metadata
├── services.yaml            # Service definitions and schemas
├── calendar.py              # Calendar platform implementation
├── sensor.py                # Sensor platform implementation
├── todo.py                  # Todo platform implementation
└── button.py                # Button platform implementation
```

### File Purposes

#### `__init__.py`
- Integration setup and teardown
- Service registration and handlers
- Event listener management
- Platform forwarding

#### `config_flow.py`
- User-friendly configuration process
- URL validation and connection testing
- Options flow for configuration updates

#### `manifest.json`
- Integration metadata and requirements
- Runtime metadata; platform registration is in integration setup
- Version and dependency information

#### `services.yaml`
- Service definitions and documentation
- Parameter schemas and validation
- User-friendly field descriptions

#### Platform Files
- **`calendar.py`**: Calendar entities for people and tags
- **`sensor.py`**: Statistics and monitoring sensors
- **`todo.py`**: Interactive todo list entities
- **`button.py`**: Refresh buttons for random lists

---

## Installation & Configuration

This integration is maintained by **Vasatismart** and is **GPL-3.0-or-later**. Dependencies retain their separate licenses. See the repository root LICENSE and third-party notices.

### HACS custom repository

Add `https://github.com/vasatismart/Keepup-Reminder-Home-Assistant-Integration` to HACS custom repositories with category **Integration**, download **KeepUp Reminder**, and restart Home Assistant. This is not a default HACS listing. The app and blueprint repositories are separate.

### Manual installation

Copy the repository's `custom_components/keepup_reminder` folder to `<HA-config>/custom_components/keepup_reminder`, then restart Home Assistant. The manifest must sit directly in that component directory—not in an enclosing repository or INTEGRATION folder.

### Connection setup and options

Open **Settings → Devices & Services → Add Integration → KeepUp Reminder**. The fields are **Backend URL or Ingress path** and **Event polling interval (seconds)**. Polling defaults to 2 seconds and has a minimum of 1 second. Sensor/todo coordinators separately refresh every 30 seconds.

With Supervisor and the app's default settings, copy its complete `/api/hassio_ingress/<token>` path from the Ingress UI, replacing the token placeholder. The integration obtains its own Supervisor session. Absolute HTTP(S) URLs are for a reachable standalone backend or deliberately exposed direct API; `localhost` refers to the Home Assistant process/container, not normally to the app container. Setup and options validate with a read-only `GET /server_time`, not a consuming event fetch. Only one entry is allowed; use options to change it.

**Security:** Keep `expose_lan: false` and the host port unmapped for Ingress. An explicitly enabled direct API is unauthenticated and can change/replace data. Never expose it to the internet.

---

## Platforms

### Calendar Platform

#### Overview
Creates calendar entities for each person and tag in the backend, plus a writable all-reminders calendar that creates unassigned reminders by default, allowing integration with Home Assistant's calendar features.

#### Entity Types

##### Person Calendars
```python
class KeepUpPersonCalendar(CalendarEntity):
    _attr_name = "John's Reminders"
    _attr_unique_id = "keepup_reminder_1"
    _attr_icon = "mdi:account-group"
```

**Features:**
- Shows all reminders assigned to a specific person
- Integrates with Home Assistant calendar views
- Create, edit, and delete reminders from the calendar view
- Supports recurring reminders via RRULE
- Timezone-aware event display

##### Tag Calendars
```python
class KeepUpTagCalendar(CalendarEntity):
    _attr_name = "Work Reminders"
    _attr_unique_id = "keepup_reminder_tag_1"
    _attr_icon = "mdi:tag"
```

**Features:**
- Shows all reminders with a specific tag
- Color-coded events based on tag colors
- Create, edit, and delete reminders from the calendar view
- Filtered calendar views by category

##### All Reminders Calendar
```python
class KeepUpAllRemindersCalendar(CalendarEntity):
    _attr_name = "All Reminders"
    _attr_unique_id = "keepup_reminder_all"
```

**Features:**
- Shows every reminder in one place
- Create, edit, and delete reminders from the calendar view
- New reminders start unassigned, with no automatic person or tag

#### Calendar Events
```python
CalendarEvent(
    summary="Buy groceries",
    start=datetime(2024, 1, 15, 18, 0, tzinfo=timezone.utc),
    end=datetime(2024, 1, 15, 19, 0, tzinfo=timezone.utc),
    description="Get milk, bread, and eggs",
    location=None
)
```

#### Usage Examples
```yaml
# Calendar automation
automation:
  - alias: "Reminder Due"
    trigger:
      platform: calendar
      event: start
      entity_id: calendar.john_s_reminders
    action:
      - service: notify.mobile_app
        data:
          message: "Reminder: {{ trigger.event.summary }}"
```

### Sensor Platform

#### Overview
Provides comprehensive monitoring and statistics through various sensor entities.

#### System Sensors
```python
# Core system statistics
KeepUpSystemSensor(coordinator, "total_reminders", "Total Reminders", "mdi:format-list-numbered")
KeepUpSystemSensor(coordinator, "overdue_reminders", "Overdue Reminders", "mdi:alert")
KeepUpSystemSensor(coordinator, "upcoming_reminders", "Upcoming Reminders", "mdi:calendar-clock")
KeepUpSystemSensor(coordinator, "due_today", "Due Today", "mdi:calendar-today")
KeepUpSystemSensor(coordinator, "due_this_week", "Due This Week", "mdi:calendar-week")
KeepUpSystemSensor(coordinator, "high_priority", "High Priority", "mdi:priority-high")
KeepUpSystemSensor(coordinator, "completed_today", "Completed Today", "mdi:check-circle")
```

#### Person Sensors
```python
# Per-person statistics
KeepUpPersonSensor(coordinator, person, "overdue", f"{person['name']} Overdue", "mdi:alert")
KeepUpPersonSensor(coordinator, person, "due_today", f"{person['name']} Due Today", "mdi:calendar-today")
KeepUpPersonSensor(coordinator, person, "due_this_week", f"{person['name']} Due This Week", "mdi:calendar-week")
KeepUpPersonSensor(coordinator, person, "total", f"{person['name']} Total", "mdi:format-list-numbered")
```

#### Tag Sensors
```python
# Per-tag statistics
KeepUpTagSensor(coordinator, tag, "overdue", f"{tag['name']} Overdue", "mdi:alert")
KeepUpTagSensor(coordinator, tag, "due_today", f"{tag['name']} Due Today", "mdi:calendar-today")
KeepUpTagSensor(coordinator, tag, "due_this_week", f"{tag['name']} Due This Week", "mdi:calendar-week")
KeepUpTagSensor(coordinator, tag, "total", f"{tag['name']} Total", "mdi:format-list-numbered")
```

#### Data Update Coordinator
```python
coordinator = DataUpdateCoordinator(
    hass,
    _LOGGER,
    name="keepup_sensor",
    update_method=lambda: fetch_people_tags_and_reminders(people_url, tags_url, reminders_url),
    update_interval=timedelta(seconds=30),
)
```

#### Usage Examples
```yaml
# Sensor-based automation
automation:
  - alias: "High Priority Alert"
    trigger:
      platform: numeric_state
      entity_id: sensor.high_priority
      above: 0
    action:
      - service: notify.mobile_app
        data:
          message: "You have {{ states('sensor.high_priority') }} high priority reminders"
```

### Todo Platform

#### Overview
Creates interactive todo list entities for each person and tag, plus special statistical lists.
The person, tag, and summary todo lists are writable, so Home Assistant can add, edit, complete, and delete reminders directly. New reminders created from summary lists stay unassigned unless you add a person or tag later. The statistical lists stay read-only.

#### Entity Types

##### Person Todo Lists
```python
class PersonTodoListEntity(TodoListEntity):
    def __init__(self, coordinator, person, reminders_url):
        self._person = person
        self._attr_name = f"{person['name']}'s Reminders"
        self._attr_unique_id = f"keepup_todo_person_{person['id']}"
```

**Features:**
- Shows all reminders for a specific person
- Interactive completion via Home Assistant UI
- Create, edit, and delete reminders from the list view
- Real-time updates when reminders are completed
- Filtered by person assignment

##### Tag Todo Lists
```python
class TagTodoListEntity(TodoListEntity):
    def __init__(self, coordinator, tag, reminders_url):
        self._tag = tag
        self._attr_name = f"{tag['name']} Reminders"
        self._attr_unique_id = f"keepup_todo_tag_{tag['id']}"
```

**Features:**
- Shows all reminders with a specific tag
- Color-coded items based on tag colors
- Create, edit, and delete reminders from the list view
- Category-based organization

##### Statistical Todo Lists
```python
class RecentRemindersTodoList(TodoListEntity):
    _attr_name = "Recent Reminders"
    _attr_unique_id = "keepup_todo_recent"

class UpcomingRemindersTodoList(TodoListEntity):
    _attr_name = "Upcoming Reminders"
    _attr_unique_id = "keepup_todo_upcoming"

class RandomRemindersTodoList(TodoListEntity):
    _attr_name = "Random Reminders"
    _attr_unique_id = "keepup_todo_random"
```

**Features:**
- Shows a shuffled list of incomplete reminders
- Create, edit, and delete reminders from the list view
- New reminders start without an automatic person or tag assignment

##### Person/Tag Random Lists
```python
class PersonRandomRemindersTodoList(TodoListEntity):
    _attr_name = f"{person['name']} Random Reminders"
    _attr_unique_id = f"keepup_todo_person_random_{person['id']}"

class TagRandomRemindersTodoList(TodoListEntity):
    _attr_name = f"{tag['name']} Random Reminders"
    _attr_unique_id = f"keepup_todo_tag_random_{tag['id']}"
```

#### Todo Item Structure
```python
TodoItem(
    summary="Buy groceries",
    uid="123",
    status="needs_action",
    due=datetime(2024, 1, 15, 18, 0, tzinfo=timezone.utc)
)
```

#### Usage Examples
```yaml
# Todo-based automation
automation:
  - alias: "Todo Item Completed"
    trigger:
      platform: event
      event_type: todo_item_completed
      event_data:
        entity_id: todo.john_s_reminders
    action:
      - service: notify.mobile_app
        data:
          message: "Completed: {{ trigger.event.data.item.summary }}"
```

### Button Platform

#### Overview
Provides refresh buttons for updating random reminder lists.

#### Button Types

##### Global Refresh Button
```python
class RefreshRandomRemindersButton(ButtonEntity):
    _attr_name = "Refresh Random Reminders"
    _attr_unique_id = "keepup_refresh_random_reminders_button"
    _attr_icon = "mdi:refresh"
```

**Features:**
- Refreshes all random reminder lists

---

## Add-on vs Standalone Deployment

This integration supports two deployment modes for the KeepUp backend:

- **HA Add-on (Ingress)** — Recommended when running the backend as a Home Assistant add-on. Set the integration `URL` to the add-on ingress path (for example `/api/hassio_ingress/<token>`). The integration creates a Supervisor Ingress session and sends its session cookie on API requests; a browser's logged-in cookie is not required.

- **Standalone (Docker or external host)** — If you run the backend as a separate Docker container or host, set the integration `URL` to an absolute HTTP address Home Assistant can reach, e.g. `http://192.168.1.50:11446` or `http://keepup.example.local:11446`.

Notes:
- The integration accepts an ingress-style path or an absolute `http://`/`https://` URL. For ingress paths, Home Assistant must have the Supervisor integration available so the integration can create its own session.
- The backend exposes a durable `/events` outbox. `GET /events` is non-destructive by default; each event has `id`, `type`, `data`, and `ts` fields. The integration should fire each event, then `POST /events/ack` with `{"ids": ["<event-id>"]}` only after processing succeeds. The legacy `?consume=true` option deletes on read and should not be used for new clients.

Configuration examples
- Ingress (HA add-on): `/api/hassio_ingress/abcd1234`
- Standalone Docker: `http://192.168.1.50:11446`

Poll interval (`poll_interval`)
- The integration polls the backend's `/events` endpoint on a configurable interval. Default: `2` seconds.
- To change it: Go to **Configuration → Integrations → KeepUp Reminder → Options** and set `poll_interval` (integer >= 1). Increase the interval for lower network / CPU usage on busy systems.

Testing checklist
- Restart or reload the backend so it serves the new `/events` endpoint.
- Verify `GET http://<backend>/events` returns JSON: `{"events": []}` or queued events.
- Ensure the integration `URL` matches the backend access method (ingress path or absolute URL) and check Home Assistant logs for event poller activity.

### Docker Compose & TLS (Standalone)

Example `docker-compose.yml` for running the backend standalone and fronting it with an nginx reverse proxy for TLS:

```yaml
version: '3.8'
services:
  keepup_backend:
    image: your-registry/keepup-reminder:latest
    container_name: keepup_backend
    restart: unless-stopped
    ports:
      - "11446:11446"
    volumes:
      - ./data:/data

  nginx:
    image: nginx:stable
    ports:
      - "80:80"
      - "443:443"
    volumes:
      - ./nginx/conf.d:/etc/nginx/conf.d:ro
      - ./certs:/etc/ssl/certs:ro
    depends_on:
      - keepup_backend

```

Example `nginx` server block (TLS termination, proxy to backend):

```nginx
server {
    listen 443 ssl;
    server_name keepup.example.com;

    ssl_certificate /etc/ssl/certs/fullchain.pem;
    ssl_certificate_key /etc/ssl/certs/privkey.pem;

    location / {
        proxy_pass http://keepup_backend:11446/;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
    }
}

server {
    listen 80;
    server_name keepup.example.com;
    return 301 https://$host$request_uri;
}
```

Notes:
- Point the integration `URL` to `https://keepup.example.com` (or whichever host you configure).
- Use a valid TLS certificate (Let's Encrypt or other CA) to secure the connection.
- Ensure Home Assistant can resolve and reach the proxy host.
- If you host the backend publicly, restrict access via firewall or further auth to avoid exposing reminder data.


- Global system-wide refresh
- Always enabled and visible

##### Person Refresh Buttons
```python
class PersonRefreshRandomButton(ButtonEntity):
    _attr_name = f"Refresh Random Reminders for {person['name']}"
    _attr_unique_id = f"keepup_refresh_person_random_reminders_button_{person['id']}"
    _attr_entity_registry_enabled_default = False
```

**Features:**
- Refreshes random lists for specific person
- Hidden by default (can be enabled)
- Person-specific randomization

##### Tag Refresh Buttons
```python
class TagRefreshRandomButton(ButtonEntity):
    _attr_name = f"Refresh Random Reminders for {tag['name']}"
    _attr_unique_id = f"keepup_refresh_tag_random_reminders_button_{tag['id']}"
    _attr_entity_registry_enabled_default = False
```

**Features:**
- Refreshes random lists for specific tag
- Hidden by default (can be enabled)
- Tag-specific randomization

#### Usage Examples
```yaml
# Button automation
automation:
  - alias: "Refresh Random Lists"
    trigger:
      platform: event
      event_type: button_pressed
      event_data:
        entity_id: button.refresh_random_reminders
    action:
      - service: keepup_reminder.update_random_reminders
```

---

## Services

### Core Services

#### `keepup_reminder.get_reminders`
Fetches reminders from the backend with optional filtering.

**Parameters:**
```yaml
person_ids: [1, 2, "john"]          # Person IDs or names
tag_ids: ["work", "urgent", 3]      # Tag IDs or names
priority: "high"                    # Priority filter
order_by: "due_soonest"             # Sort order
limit: 10                           # Maximum results
skip: 0                             # Pagination offset
action_id: "keepup.mobile_filtered_notifications"  # Optional routing ID; echoed in keepup_reminder_reminders
no_tags: false                      # Only reminders without tags
no_people: false                    # Only reminders without people
no_due_date: false                  # Only reminders without due dates
date_start: "2024-01-01"            # Start date filter
date_end: "2024-01-31"              # End date filter
search: "groceries"                 # Text search
is_recurring: true                  # Recurring filter
has_followup: true                  # Follow-up filter
color: "#ff0000"                    # Color filter
```

**Response Event:**
```yaml
event_type: keepup_reminder_reminders
event_data:
  reminders: [...]                   # Array of reminder objects
  filters: {...}                     # Applied backend filters
  action_id: "keepup.mobile_filtered_notifications" # Optional caller-supplied routing ID
```

`action_id` is copied into the event payload, not sent to the backend API. The Assist-list and filtered-mobile blueprints require a non-empty `action_id` that exactly matches their configured ID; calls without one still emit the event but these built-in listeners ignore it. The scheduled report tags its fetch as `keepup.scheduled_reminder_report`. Custom event listeners should compare `trigger.event.data.action_id` when they need to ignore unrelated or untagged fetches.

#### `keepup_reminder.get_next_reminder`
Gets upcoming reminders for a specific person.

**Parameters:**
```yaml
person: "john"                      # Person name or ID
count: 3                           # Number of reminders to return
```

**Response Event:**
```yaml
event_type: keepup_reminder_next_reminder
event_data:
  person: "john"
  result: "Buy groceries at Mon, Jan 15, 2024 — 6:00 PM"
```

#### `keepup_reminder.add_reminder_natural`
Creates a reminder using natural language parsing.

**Parameters:**
```yaml
text: "Remind John to buy groceries tomorrow at 6pm"
conversation_id: "abc123"           # Optional conversation tracking
```

**Response Event:**
```yaml
event_type: keepup_reminder_add_reminder_natural
event_data:
  text: "Remind John to buy groceries tomorrow at 6pm"
  result:
    success: true
    reminder: {...}                 # Created reminder object
    summary: "Created reminder for John to buy groceries tomorrow at 6pm"
  conversation_id: "abc123"
```

#### `keepup_reminder.manage_reminder`
Manages existing reminders (complete, postpone, update).

**Parameters:**
```yaml
id: 123                            # Reminder ID
action: "complete"                  # Action type
postpone_hours: 2                  # Hours to postpone (for postpone action)
title: "Updated title"             # New title (for update action)
description: "Updated description" # New description (for update action)
priority: "high"                   # New priority (for update action)
color: "#ff0000"                   # New color (for update action)
due_date: "2024-01-16T18:00:00Z"   # New due date (for update action)
```

**Action Types:**
- `complete`: Mark reminder as completed
- `postpone`: Postpone reminder by specified hours
- `update`: Update reminder fields

#### `keepup_reminder.update_random_reminders`
Updates random reminder lists.

**Parameters:**
```yaml
person_id: 1                       # Update for specific person
tag_id: 2                          # Update for specific tag
# If neither specified, updates all random lists
```

### Service Usage Examples

#### Basic Reminder Management
```yaml
# Get all high priority reminders
service: keepup_reminder.get_reminders
data:
  priority: "high"
  limit: 5

# Add a natural language reminder
service: keepup_reminder.add_reminder_natural
data:
  text: "Remind Sarah to call the dentist next Monday at 2pm"

# Complete a reminder
service: keepup_reminder.manage_reminder
data:
  id: 123
  action: "complete"

# Postpone a reminder
service: keepup_reminder.manage_reminder
data:
  id: 123
  action: "postpone"
  postpone_hours: 24
```

#### Advanced Filtering
```yaml
# Get work-related reminders for John due this week
service: keepup_reminder.get_reminders
data:
  person_ids: ["john"]
  tag_ids: ["work"]
  date_start: "2024-01-15T00:00:00Z"
  date_end: "2024-01-21T23:59:59Z"
  order_by: "due_soonest"
  limit: 20
```

#### Automation Integration
```yaml
automation:
  - alias: "Morning Reminder Check"
    trigger:
      platform: time
      at: "08:00:00"
    action:
      - service: keepup_reminder.get_reminders
        data:
          due_today: true
          priority: "high"
      - service: notify.mobile_app
        data:
          message: "You have {{ states('sensor.high_priority') }} high priority reminders today"
```

---

## Events

### Backend Events (Received)

#### `keepup_backend_reminder_due`
Fired when a reminder becomes due.

**Event Data:**
```json
{
  "id": 123,
  "title": "Buy groceries",
  "description": "Get milk, bread, and eggs",
  "due_date": "2024-01-15T18:00:00Z",
  "person_ids": [1, 2],
  "person_names": ["John", "Sarah"],
  "tag_ids": [3, 4],
  "tag_names": ["shopping", "urgent"],
  "priority": "high",
  "status": "due"
}
```

#### `keepup_backend_reminder_updated`
Fired when a reminder is updated.

**Event Data:**
```json
{
  "id": 123,
  "title": "Buy groceries",
  "description": "Get milk, bread, and eggs",
  "due_date": "2024-01-15T18:00:00Z",
  "person_ids": [1, 2],
  "person_names": ["John", "Sarah"],
  "tag_ids": [3, 4],
  "tag_names": ["shopping", "urgent"],
  "priority": "high",
  "status": "completed"
}
```

### Integration Events (Fired)

#### `keepup_reminder_reminder_due`
Fired when processing a due reminder event.

#### `keepup_reminder_reminder_completed`
Fired when processing a completed reminder event.

#### `keepup_reminder_reminder_updated`
Fired when processing an updated reminder event.

#### `keepup_reminder_reminders`
Fired in response to `get_reminders` service call.

#### `keepup_reminder_next_reminder`
Fired in response to `get_next_reminder` service call.

#### `keepup_reminder_add_reminder_natural`
Fired in response to `add_reminder_natural` service call.

### Event Usage Examples

#### Event-Based Automation
```yaml
automation:
  - alias: "Reminder Due Notification"
    trigger:
      platform: event
      event_type: keepup_reminder_reminder_due
    action:
      - service: notify.mobile_app
        data:
          title: "Reminder Due"
          message: "{{ trigger.event.data.title }}"
          data:
            reminder_id: "{{ trigger.event.data.id }}"
            priority: "{{ trigger.event.data.priority }}"

  - alias: "High Priority Alert"
    trigger:
      platform: event
      event_type: keepup_reminder_reminder_due
    condition:
      condition: template
      value_template: "{{ trigger.event.data.priority == 'high' }}"
    action:
      - service: notify.mobile_app
        data:
          title: "🚨 High Priority Reminder"
          message: "{{ trigger.event.data.title }}"
```

#### Service Response Handling
```yaml
automation:
  - alias: "Process Reminder Search"
    trigger:
      platform: event
      event_type: keepup_reminder_reminders
    condition:
      - condition: template
        value_template: "{{ trigger.event.data.get('action_id', '') == 'keepup.mobile_filtered_notifications' }}"
    action:
      - service: notify.mobile_app
        data:
          title: "Reminder Search Results"
          message: "Found {{ trigger.event.data.reminders | length }} reminders"
```

---

## Configuration Flow

### Setup Process

#### Step 1: User Input
```python
async def async_step_user(self, user_input=None):
    if user_input is not None:
        url = user_input[CONF_URL]
        if not url.startswith("http"):
            errors[CONF_URL] = "invalid_url"
        else:
            return self.async_create_entry(title="KeepUp Reminder", data={CONF_URL: url})
```

**Validation:**
- URL must start with `http://` or `https://`
- Basic format validation
- Connection testing (future enhancement)

#### Step 2: Entry Creation
```python
return self.async_create_entry(
    title="KeepUp Reminder",
    data={CONF_URL: url}
)
```

### Options Flow

#### Configuration Updates
```python
class KeepUpReminderOptionsFlowHandler(config_entries.OptionsFlow):
    async def async_step_init(self, user_input=None):
        if user_input is not None:
            url = user_input[CONF_URL]
            if not url.startswith("http"):
                errors[CONF_URL] = "invalid_url"
            else:
                return self.async_create_entry(title="", data={CONF_URL: url})
```

**Features:**
- Update URL without removing integration
- Preserve existing configuration
- Same validation as initial setup

### Configuration Storage

#### Entry Data
```python
{
    "url": "http://localhost:11446"
}
```

#### Options Data
```python
{
    "url": "http://localhost:11446"
}
```

---

## Data Flow

### Initial Setup
1. **Configuration**: User provides ADDON URL
2. **Validation**: URL format and connectivity check
3. **Platform Setup**: Initialize all platform modules
4. **Data Fetch**: Initial data retrieval from backend
5. **Entity Creation**: Create entities based on backend data

### Runtime Operation
1. **Coordinator Updates**: Regular data synchronization (30s intervals)
2. **Event Processing**: Real-time event handling from backend
3. **Service Calls**: Handle user-initiated service requests
4. **Entity Updates**: Update entity states based on new data

### Error Handling
1. **Connection Failures**: Graceful degradation with retry logic
2. **Data Errors**: Fallback to cached data when possible
3. **Service Errors**: User-friendly error messages
4. **Platform Errors**: Individual platform error isolation

### Data Synchronization

#### Coordinator Pattern
```python
coordinator = DataUpdateCoordinator(
    hass,
    _LOGGER,
    name="keepup_sensor",
    update_method=lambda: fetch_people_tags_and_reminders(people_url, tags_url, reminders_url),
    update_interval=timedelta(seconds=30),
)
```

**Benefits:**
- Centralized data management
- Automatic retry on failures
- Efficient entity updates
- Reduced API calls

#### Event-Driven Updates
```python
async def handle_reminder_event(event):
    data = event.data
    # Process event data
    hass.bus.async_fire(event_type, event_data)
```

**Benefits:**
- Real-time updates
- Reduced polling overhead
- Immediate response to changes
- Efficient resource usage

---

## Development Guide

### Setting Up Development Environment

The complete regression suite is in the sibling **Home-Assistant-Apps** repository, not an absent `requirements-dev.txt`. Check out all three approved repositories side by side. From `Home-Assistant-Apps`:

```bash
uv venv --python 3.14 .venv
uv pip install --python .venv/bin/python -r tests/requirements.txt
env -u PYTHONPATH -u PYTHONHOME PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -m pytest -q -p no:cacheprovider
```

This targets Home Assistant 2026.12.3 and pytest 9.2.0. Run a specific shipped file with `python -m pytest tests/keepup_calendar_contract.py -q`. The suite sandboxes storage before collection. The integration's runtime does not require the contributor checkouts or test environment. Further feature-development code below is illustrative pseudocode, not additional shipped files or a claim of live Home Assistant/device validation.

### Code Structure Guidelines

#### File Organization
- **Platform Files**: One file per platform (calendar.py, sensor.py, etc.)
- **Core Integration**: Main setup in `__init__.py`
- **Configuration**: Setup flow in `config_flow.py`
- **Services**: Definitions in `services.yaml`

#### Coding Standards
- **Type Hints**: Use type annotations throughout
- **Async/Await**: Use async functions for I/O operations
- **Error Handling**: Comprehensive exception handling
- **Logging**: Use structured logging with appropriate levels
- **Documentation**: Docstrings for all functions and classes

#### Home Assistant Best Practices
- **Entity Naming**: Use descriptive, user-friendly names
- **Unique IDs**: Stable, unique identifiers for all entities
- **State Management**: Proper state updates and attributes
- **Service Design**: Clear, well-documented service interfaces
- **Event Handling**: Efficient event processing and firing

### Adding New Features

#### 1. New Platform
```python
# Create new_platform.py
from homeassistant.components.new_platform import NewPlatformEntity
from homeassistant.helpers.entity_platform import AddEntitiesCallback

async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback):
    """Set up the new platform."""
    # Implementation here
    pass

class KeepUpNewPlatformEntity(NewPlatformEntity):
    def __init__(self, coordinator, data):
        self._coordinator = coordinator
        self._data = data
        # Entity setup
```

#### 2. New Service
```python
# In __init__.py
async def handle_new_service(call):
    """Handle new service call."""
    # Service implementation
    pass

# Register service
hass.services.async_register(DOMAIN, "new_service", handle_new_service)
```

```yaml
# In services.yaml
new_service:
  name: New Service
  description: Description of the new service
  fields:
    parameter:
      name: Parameter
      description: Parameter description
      required: true
      selector:
        text: {}
```

#### 3. New Event
```python
# Fire event
hass.bus.async_fire("keepup_reminder_new_event", {
    "data": "value"
})
```

### Testing

#### Unit Tests
```python
# Illustrative new test, not a shipped test file
import pytest
from unittest.mock import AsyncMock, patch
from custom_components.keepup_reminder.sensor import KeepUpSystemSensor

@pytest.mark.asyncio
async def test_sensor_update():
    """Test sensor update functionality."""
    coordinator = AsyncMock()
    sensor = KeepUpSystemSensor(coordinator, "test", "Test Sensor", "mdi:test")
    
    # Test implementation
    assert sensor.name == "Test Sensor"
```

#### Integration Tests
```python
# tests/test_integration.py
from homeassistant.setup import async_setup_component
from homeassistant.const import CONF_URL

async def test_integration_setup(hass):
    """Test integration setup."""
    config = {
        DOMAIN: {
            CONF_URL: "http://localhost:11446"
        }
    }
    
    result = await async_setup_component(hass, DOMAIN, config)
    assert result
```

#### Manual Testing
1. **Local Development**: Test with local Home Assistant instance
2. **Service Testing**: Use Developer Tools → Services
3. **Event Testing**: Use Developer Tools → Events
4. **UI Testing**: Test all platforms in Home Assistant UI

### Debugging

#### Logging
```python
import logging
_LOGGER = logging.getLogger(__name__)

_LOGGER.debug("Debug message")
_LOGGER.info("Info message")
_LOGGER.warning("Warning message")
_LOGGER.error("Error message")
```

#### Common Debugging Techniques
1. **Enable Debug Logging**: Add to `configuration.yaml`
   ```yaml
   logger:
     default: info
     logs:
       custom_components.keepup_reminder: debug
   ```

2. **Service Testing**: Use Developer Tools → Services
3. **Event Monitoring**: Use Developer Tools → Events
4. **State Inspection**: Use Developer Tools → States

#### Common Issues
1. **Import Errors**: Check Python path and dependencies
2. **Configuration Errors**: Validate configuration format
3. **Network Issues**: Check connectivity to backend
4. **Entity Issues**: Verify entity registration and updates

---

## Troubleshooting

### Common Problems

#### 1. Integration Won't Load
**Symptoms**: Integration fails to load or shows errors

**Solutions**:
- Check Home Assistant logs for error messages
- Verify all files are in correct location
- Check Python dependencies and versions
- Validate `manifest.json` format

#### 2. Connection Issues
**Symptoms**: Can't connect to ADDON backend

**Solutions**:
- Verify ADDON is running and accessible
- Check URL format and network connectivity
- Test connection manually (curl/wget)
- Check firewall and network settings

#### 3. Entities Not Appearing
**Symptoms**: No entities created after setup

**Solutions**:
- Check backend API responses
- Verify coordinator data fetching
- Check entity registration in platform files
- Review Home Assistant logs for errors

#### 4. Services Not Working
**Symptoms**: Service calls fail or return errors

**Solutions**:
- Check service registration in `__init__.py`
- Verify service schema in `services.yaml`
- Test service parameters and validation
- Check backend API responses

#### 5. Events Not Firing
**Symptoms**: Expected events not appearing

**Solutions**:
- Verify event listener registration
- Check event data format
- Test event firing manually
- Review event handling logic

### Performance Optimization

#### Data Fetching
- **Batch Requests**: Combine multiple API calls
- **Caching**: Implement appropriate caching strategies
- **Pagination**: Use pagination for large datasets
- **Selective Updates**: Update only changed data

#### Entity Management
- **Efficient Updates**: Update only changed entities
- **State Management**: Minimize state updates
- **Attribute Optimization**: Only include necessary attributes
- **Memory Management**: Clean up unused data

#### Event Handling
- **Event Filtering**: Filter events at source when possible
- **Batch Processing**: Process multiple events together
- **Async Processing**: Use async operations for I/O
- **Error Recovery**: Implement robust error handling

### Monitoring and Maintenance

#### Health Checks
- **API Connectivity**: Monitor backend connectivity
- **Entity States**: Check entity update frequency
- **Service Performance**: Monitor service response times
- **Error Rates**: Track error frequencies

#### Log Analysis
- **Error Patterns**: Identify common error patterns
- **Performance Issues**: Monitor slow operations
- **Usage Patterns**: Track service and event usage
- **Resource Usage**: Monitor memory and CPU usage

#### Backup and Recovery
- **Configuration Backup**: Backup integration configuration
- **Entity Backup**: Export entity configurations
- **Automation Backup**: Backup related automations
- **Recovery Procedures**: Document recovery steps

### Support and Resources

#### Documentation
- **Home Assistant Developer Docs**: Platform development guides
- **Integration Examples**: Reference other integrations
- **API Documentation**: Backend API documentation
- **Community Forums**: Home Assistant community support

#### Development Tools
- **Home Assistant Dev Tools**: Built-in development utilities
- **VS Code Extensions**: Home Assistant development extensions
- **Testing Frameworks**: pytest and pytest-homeassistant
- **Code Linters**: flake8, black, mypy

#### Community Support
- **GitHub Issues**: Report bugs and request features
- **Discord/Slack**: Real-time community support
- **Forums**: Detailed discussion and help
- **Documentation**: User and developer documentation

---

## Conclusion

This documentation provides a comprehensive overview of the KeepUp Reminders INTEGRATION. The integration is designed to be:

- **User-Friendly**: Intuitive configuration and usage
- **Feature-Rich**: Multiple platforms and services
- **Reliable**: Robust error handling and recovery
- **Extensible**: Modular architecture for easy expansion
- **Well-Integrated**: Seamless Home Assistant integration

The integration provides a complete bridge between Home Assistant and the KeepUp Reminders ADDON, enabling powerful automation and user interaction capabilities.

For additional support or feature requests, refer to the project repository or contact the development team.

---

*Last Updated: January 2024*
*Version: 0.1.0*

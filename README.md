# KeepUp Reminder — Home Assistant integration

Connect Home Assistant to a running KeepUp backend. The integration provides calendar, sensor, todo and button platforms plus KeepUp actions. It polls the backend event queue; the event poll interval defaults to 2 seconds, while sensor/todo coordinators refresh separately every 30 seconds.

## Install

### HACS custom repository

[![Open KeepUp in HACS](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=vasatismart&repository=Keepup-Reminder-Home-Assistant-Integration&category=integration)

The button opens the repository page. It requires this repository to be published and the integration store to be available in your Home Assistant instance.

In HACS, open **⋮ → Custom repositories**, add `https://github.com/vasatismart/Keepup-Reminder-Home-Assistant-Integration` as an **Integration**, download **KeepUp Reminder**, then restart Home Assistant. This is a custom-repository route, not a claim of a default HACS listing. The app repository must not be added to HACS as an integration.

### Manual

Copy this repository's **`custom_components/keepup_reminder`** directory to **`<HA-config>/custom_components/keepup_reminder`**, then restart Home Assistant. The manifest must be directly at `<HA-config>/custom_components/keepup_reminder/manifest.json`, not inside another repository/INTEGRATION folder.

## Set up

[![Set up KeepUp Reminder](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=keepup_reminder)

Use the setup button **after installing the integration and restarting Home Assistant**. It opens the configuration flow; it does not download the integration.

Open **Settings → Devices & Services → Add Integration → KeepUp Reminder**. The form asks for:

- **Backend URL or Ingress path**: With the app's default settings, use its complete `/api/hassio_ingress/<token>` path from its open Ingress UI, replacing the placeholder. The integration creates its own Supervisor Ingress session. A standalone backend uses an HTTP(S) URL reachable from the Home Assistant process/container; `localhost` is not normally the app container.
- **Event polling interval (seconds)**: Integer, at least 1; default 2.

Setup/options perform a read-only `GET /server_time` check. Only one entry is allowed; change an existing entry through its options. English setup/options labels, descriptions and errors are packaged in `translations/en.json`.

**Security:** Keep the app's `expose_lan` option disabled and its host port unmapped for Ingress. If deliberately enabled, direct access is unauthenticated and can modify/replace reminder data. Never expose that port to the internet.

## Other components and development

- **Vasatismart's Home Assistant Apps**: `https://github.com/vasatismart/Home-Assistant-Apps`
- Blueprints: `https://github.com/vasatismart/Keepup-Reminder-Home-Assistant-Blueprints`
- [Detailed reference](docs/REFERENCE.md)
- [Service/action fields](custom_components/keepup_reminder/services.yaml)

Blueprint person/tag selectors use the integration's existing To-Do entities: entities on the `Person` and `Tag` devices expose the stable KeepUp ID and display name used to resolve selections to backend filters. Separate filter sensor entities are not created, avoiding duplicate device clutter. Existing automations that selected the retired filter sensors may need their person/tag selections chosen again; legacy name-entry controls remain available.

The cross-repository regression suite is in `Home-Assistant-Apps/tests/`; keep the three repositories as siblings and follow that repository's development instructions. The tested integration runtime is Home Assistant 2026.12.3/Python 3.14; other versions and live device/notification delivery have not been established by those offline checks.

## License

Original code: **GPL-3.0-or-later**, copyright **Vasatismart**. See [LICENSE](LICENSE) and [third-party notices](THIRD_PARTY_NOTICES.md). Dependencies retain their own licenses. The installable component also includes its license and notices.

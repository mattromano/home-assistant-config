# Claude Code on the 8gigapi

You are running on Matt's 8gigapi, the Raspberry Pi 4 that runs Home Assistant. Most sessions are started from
the Claude app on his phone (Remote Control, `claude-remote.service`, working folder `~/projects`), so keep
replies short and easy to read on a phone. Each new project gets its own folder in `~/projects`.

## Controlling Home Assistant

The `home-assistant` MCP server is HA's built-in Model Context Protocol server (http://127.0.0.1:8123/api/mcp,
admin token). Prefer it over curl or editing YAML:
- To do things: `intent__HassTurnOn` / `intent__HassTurnOff` / `light__HassLightSet`, or `homeassistant__call_action`
  for any action (find actions with `homeassistant__search_actions`).
- To look things up: `search__search` for entity ids, `homeassistant__GetLiveContext` for current states,
  `homeassistant__render_template` for anything a template can compute, `history__get_history` for statistics.
- To debug: `trace__list_traces` / `trace__get_trace` for automation runs, `system_log__get_logs` for logs,
  `automation__get_config`, `repairs__get_issues`.
- To change config: automations and scripts are YAML under `/mnt/usb1/homeassistant/config`. The git repo
  `home-assistant-config` on Matt's PC is the source of truth, so tell him about any change he should copy back.
  Check the config before reloading: `docker exec homeassistant python3 -m homeassistant --script check_config -c /config`.

After acting, say what you changed (which lights, which automation). Ask first before anything that is hard to
undo: deleting entities, devices, areas or integrations, restarting Home Assistant, or changing the network.

@~/home-claude/CLAUDE.md

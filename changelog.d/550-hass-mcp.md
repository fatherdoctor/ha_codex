**The bundled Home Assistant MCP server now reports a failed action as failed.** Before, its tool for Home Assistant
actions answered "success" also when Home Assistant refused the action or did not answer, so Codex could tell a user
that something was done when it was not. Now Codex gets the failure and its error message. The app moves from hass-mcp
0.6.0 to 0.6.4, with the same 29 tools. The new version also finds an entity when the search ends with a word for the
kind of device, such as "kitchen ceiling light" for an entity named "Kitchen Ceiling".

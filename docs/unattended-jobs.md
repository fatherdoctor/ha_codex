# A job that runs with nobody there

In a [scheduled run](app-reference.md#scheduled-runs), a step that needs your permission, such as a Home Assistant
action, is refused at once. The run finishes what it can and ends as **stopped early**.

## The way

The scheduled run only writes a file, and a Home Assistant automation sees the file and does the action. You write
that action once, in the automation; Codex cannot choose another one through the file.

## Example: a new picture every hour

**1. Folder.** Create `/media/pictures/incoming`, and put any PNG picture in it for step 3. Let Home Assistant use the
folder, in `configuration.yaml`, then restart Home Assistant:

```yaml
homeassistant:
  allowlist_external_dirs:
    - /media/pictures/incoming
```

**2. Folder watcher.** Under **Settings** > **Devices & services**, choose **Add Integration**, search for
**Folder watcher** and follow the prompts for that folder. It creates event entities. An event has the attribute
`event_type` (`created`, `modified`, `deleted`, `moved` or `closed`), and a `moved` event, which includes a rename, also
has `dest_file` and `dest_folder`. See Home Assistant's
[Folder watcher page](https://www.home-assistant.io/integrations/folder_watcher/).

**3. Camera.** Add the [Local file](https://www.home-assistant.io/integrations/local_file/) integration with your first
picture. The example calls its camera `camera.hourly_picture`.

**4. Schedule.** Schedule a chat hourly, with **Ask for approval**, and this prompt:

> Make the picture. Write it to `/media/pictures/incoming` under a temporary name, then rename it in that folder to the
> date and hour, as in `2026-01-31-h14.png`. Call no Home Assistant action.

**5. Automation.** Replace `event.incoming_pictures` with the entity that Folder watcher created, and the camera with yours.

```yaml
alias: Show the hourly picture
triggers:
  - trigger: state
    entity_id: event.incoming_pictures
conditions:
  - condition: template
    value_template: >
      {{ trigger.from_state is not none and trigger.from_state.state != 'unavailable'
         and trigger.to_state.attributes.event_type == 'moved'
         and trigger.to_state.attributes.dest_folder == '/media/pictures/incoming'
         and trigger.to_state.attributes.dest_file is match('^\d{4}-\d{2}-\d{2}-h\d{2}\.png$') }}
actions:
  - action: local_file.update_file_path
    target:
      entity_id: camera.hourly_picture
    data:
      file_path: "/media/pictures/incoming/{{ trigger.to_state.attributes.dest_file }}"
```

## Limits

- The automation must trust neither the file's name nor its content. Keep the check of the whole name.
- Never let it run a command, a script name or a template that comes from the file.
- A schedule on **Read only** cannot write the file. **Ask for approval** follows the app's `codex_sandbox` option:
  with `workspace-write`, Codex can edit "the `/media` folder"; with `read-only`, it cannot.
- To stop the job, pause the schedule or turn off the automation.

## When it does not work

1. **The run**, in its chat: did it finish, and was a step refused?
2. **The file**, in `/media/pictures/incoming`: is it there, under the expected name?
3. **The automation's trace**: did it trigger, and did the condition pass?

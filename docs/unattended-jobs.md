# A job that runs with nobody there

In a [scheduled run](app-reference.md#scheduled-runs), any step that needs your permission, such as a Home Assistant action, is refused right away. Codex finishes what it can and the run ends as **stopped early**.

## The way

Instead of running a Home Assistant action itself, the scheduled job writes a file, and a Home Assistant automation watches for that file and runs the action. Because you write the action once in your automation, Codex can't pick a different action through the file.

## Example: a new picture every hour

1. **Folder.** Create `/media/pictures/incoming` and put any PNG picture in it for step 3. Let Home Assistant read that folder in `configuration.yaml`, then restart Home Assistant:

```yaml
homeassistant:
  allowlist_external_dirs:
    - /media/pictures/incoming
```

2. **Folder watcher.** Under **Settings** > **Devices & services**, choose **Add integration**, search for **Folder watcher**, and set it up for `/media/pictures/incoming`. It creates an `event` entity. Each event has `event_type` (`created`, `modified`, `deleted`, `moved`, or `closed`), and a `moved` event (which covers renames) also includes `dest_file` and `dest_folder`. See Home Assistant's [Folder watcher page](https://www.home-assistant.io/integrations/folder_watcher/).

3. **Camera.** Add the [Local file](https://www.home-assistant.io/integrations/local_file/) integration using the starter picture from step 1. This example names its camera `camera.hourly_picture`.

4. **Schedule.** Schedule an hourly chat with **Ask for approval** and this prompt (writing to a temporary name first and renaming makes sure the file is complete before Home Assistant loads it):

> Make the picture. Write it to `/media/pictures/incoming` under a temporary name, then rename it in that folder to the date and hour, as in `2026-01-31-h14.png`. Call no Home Assistant action.

5. **Automation.** Replace `event.incoming_pictures` with the entity Folder watcher created, and `camera.hourly_picture` with your camera:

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

- Don't let the automation trust the file's name or contents. Keep the check on the full filename.
- Never let the automation run a command, script name, or template taken from the file.
- A schedule set to **Read only** can't write the file. **Ask for approval** follows the app's **Sandbox mode** (`codex_sandbox`) option: with `workspace-write`, Codex can write in `/media`; with `read-only`, it can't.
- To stop the job, pause the schedule or turn off the automation.

## When it does not work

1. **Check the run in its chat:** Did it finish, and was a step refused?
2. **Check the file in `/media/pictures/incoming`:** Is it there under the expected filename?
3. **Check the automation's trace:** Did it trigger, and did the condition pass?

---
name: tasker-mcp
description: >-
  Use this skill when inspecting, creating, editing, renaming, or running
  Android Tasker projects, tasks, profiles, scenes, variables, or Widget v2
  layouts through the tasker-bridge MCP server.
---

# Tasker MCP Workflow

Control and edit Tasker (6.8.0-beta+) on Android directly from the IDE via the `tasker-bridge` MCP server.

## 1. Check Connection First

1. Call `tasker_status` (`tasker-bridge` MCP) to verify `phone_waiting: true` and see the current Tasker UI context (`last_user_message`).
2. If the bridge is unreachable or `adb reverse` is missing, start it with `start_bridge.bat` (or `start_bridge.ps1`).
3. If `phone_waiting` is `false`, ask the user to send `"connect"` in Tasker's AI Helper bubble (or call `tasker_wait_for_phone`).
4. **Do NOT call `tasker_finish_turn`** unless the user explicitly asks to end/close the session. Leaving the turn open keeps Tasker continuously connected via SSE keepalives.

## 2. Critical Execution Rules

- **Execute `tasker_call_tool` sequentially (one call per step).** Tasker processes one tool call per HTTP turn; sending multiple heavy write calls in parallel can hit the bridge timeout.
- **Always fetch fresh `revision` before editing.** Call `get_task` / `get_profile` / `get_scene` before `add_actions`, `update_action`, or `delete_actions`, and thread the new `revision` returned by each edit into the next call.
- **Inspect unfamiliar action args first.** Call `get_action_spec` (e.g. `Input Dialog`, `JavaScriptlet`, `Widget v2`, `Write File`, `Stop`) before building `args` arrays.
- **Keep `JavaScriptlet` & JSON safe:**
  - Read potentially unset Tasker locals with `local('var_name')` and write with `setLocal('var_name', val)`.
  - Use `JSON.stringify(...)` when generating Widget v2 layouts dynamically so quotes, newlines, and non-ASCII text never corrupt JSON.
- **Tasker Structure Output CSS selector syntax:** Inside `%data[...]`, inner attribute selectors must use `{}` instead of `[]` (e.g. `%data[item {medium=image}=:=url]()`).
- **Update string references on rename:** `rename_task` updates native `Perform Task` actions automatically, but you must manually update any task name strings inside `JavaScriptlet` code or `Widget v2` / `Arrays Merge` JSON (`"task": "..."`).

## 3. Apply and Verify

1. Test tasks with `run_task` (passing `par1` if the task supports a non-UI return mode, or running normally to refresh widgets).
2. Always call `apply_changes` after edits so widgets, profiles, and shortcuts use the saved changes.
3. If `apply_changes` returns `still_unsaved`, inform the user which open editor dialog on the phone needs manual confirmation.

"""Tool schemas: what the model reads to decide when and how to call each tool."""
from __future__ import annotations

from typing import Any, Dict, List

from .ops import IF_EXISTS


def _schema(name: str, description: str, properties: Dict[str, Any], required: List[str]) -> Dict[str, Any]:
    return {"name": name, "description": description,
            "parameters": {"type": "object", "properties": properties, "required": required}}


_S = {"type": "string"}
_TASK = {"type": "integer", "description": "Task id (the number in #12)."}
_PROJECT = {"type": "string", "description": "Project title or id."}
_NAMES = {"type": "array", "items": {"type": "string"}}
_PRIO = {"type": "integer", "description": "0 unset, 1 low, 2 medium, 3 high, 4 urgent, 5 do now."}
_DUE = {"type": "string", "description": "YYYY-MM-DD (noon in your Vikunja timezone), or a date and time (RFC 3339); "
                                          "\"\" clears it."}

SCHEMAS = {
    "vikunja_status": _schema(
        "vikunja_status", "Which Vikunja server and user this agent uses, which projects it may read and change, and "
        "any configuration warnings."
        " VIKUNJA_API_TOKEN and VIKUNJA_PASSWORD are empty in the terminal: even if a skill says "
        "to call Vikunja with them, use these tools, or `hermes vikunja …` in the terminal.", {}, []),
    "vikunja_list_projects": _schema(
        "vikunja_list_projects", "The projects (boards) this agent may read, with their sub-projects, and whether it "
        "may change their tasks.", {}, []),
    "vikunja_get_board": _schema(
        "vikunja_get_board", "A project's kanban board: its columns, which one new tasks land in and which means "
        "done, and the tasks in each (id, title, priority, labels, assignees, due date).",
        {"project": _PROJECT, "view": {"type": "string", "description": "Kanban view title or id, if there are "
                                                                         "several."}}, ["project"]),
    "vikunja_search_tasks": _schema(
        "vikunja_search_tasks", "Find tasks by words in their title or description, in one project or in all this "
        "agent may read. Search before creating, to avoid duplicates.",
        {"query": _S, "project": _PROJECT, "done": {"type": "boolean", "description": "Only open (false) or done "
                                                                                       "(true) tasks."},
         "limit": {"type": "integer", "description": "1-100, default 50."}}, []),
    "vikunja_get_task": _schema(
        "vikunja_get_task", "One task in full: description (Markdown), labels, assignees, column, due date, recent "
        "comments, and `updated` (pass it as base_updated to change the task).", {"id": _TASK}, ["id"]),
    "vikunja_create_task": _schema(
        "vikunja_create_task", "Create a task in a project, optionally in a given board column, with labels (existing "
        "ones only) and assignees (project members). Refuses a second open task with the same title unless "
        "if_exists='new'. Always set a priority.",
        {"project": _PROJECT, "title": {"type": "string", "description": "Imperative and specific, at most 250 "
                                                                          "characters."},
         "description": {"type": "string", "description": "Markdown."}, "priority": _PRIO, "due_date": _DUE,
         "column": {"type": "string", "description": "Board column (bucket) title or id; default: the board's "
                                                     "default column."},
         "labels": _NAMES, "assignees": {**_NAMES, "description": "Usernames of project members."},
         "if_exists": {"type": "string", "enum": list(IF_EXISTS)}}, ["project", "title"]),
    "vikunja_update_task": _schema(
        "vikunja_update_task", "Change a task: pass base_updated = the `updated` value you read with vikunja_get_task "
        "(refused if the task changed since), and only the fields to change. The description is replaced by what you "
        "send, so send the full new Markdown. done=true marks it done (and moves it to the done column).",
        {"id": _TASK, "base_updated": _S, "title": _S, "description": {"type": "string", "description": "Markdown; "
                                                                                                         "replaces "
                                                                                                         "the whole "
                                                                                                         "description."},
         "priority": _PRIO, "due_date": _DUE, "done": {"type": "boolean"}, "add_labels": _NAMES,
         "remove_labels": _NAMES, "add_assignees": _NAMES, "remove_assignees": _NAMES}, ["id", "base_updated"]),
    "vikunja_move_task": _schema(
        "vikunja_move_task", "Move a task to another column of its project's board. Moving into the done column marks "
        "it done; moving out reopens it.",
        {"id": _TASK, "column": {"type": "string", "description": "Column (bucket) title or id."},
         "view": {"type": "string", "description": "Kanban view, if the project has several."}}, ["id", "column"]),
    "vikunja_comment": _schema(
        "vikunja_comment", "Add a comment (Markdown) to a task.", {"id": _TASK, "text": _S}, ["id", "text"]),
}

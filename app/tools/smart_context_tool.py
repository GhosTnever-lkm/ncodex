"""Workspace-bound MCP adapter; loading the bridge never builds an index."""

def tool_smart_context(args: dict) -> str:
    # The normal MCP dispatcher does not enforce JSON Schema, so validate at the
    # boundary too. Never accept cache locations, include/ignore overrides or code.
    if set(args) - {"root", "query", "max_chars", "limit", "agent_id"}:
        raise ToolError("Unknown smart_context argument; use root, query, max_chars, limit.")
    raw = args.get("root")
    query = args.get("query")
    if not isinstance(raw, str) or not raw.strip() or len(raw) > 4096 or "\x00" in raw:
        raise ToolError("root must name one explicit project directory, e.g. ./my-app.")
    if not isinstance(query, str) or not query.strip() or len(query) > 1024 or "\x00" in query:
        raise ToolError("query must contain 1–1024 characters (keywords, a symbol, or a path).")
    budget = args.get("max_chars", 8000)
    count = args.get("limit", 6)
    if type(budget) is not int or not 512 <= budget <= 16000:
        raise ToolError("max_chars must be an integer between 512 and 16000.")
    if type(count) is not int or not 1 <= count <= 20:
        raise ToolError("limit must be an integer between 1 and 20.")

    ws = WS
    # WS.resolve handles relative paths, ACL precedence and configured roots.
    base = ws.resolve(raw, write=False)
    lexical = os.path.abspath(os.path.join(ws.roots[0], expand(raw.strip())))
    if os.path.normcase(base) != os.path.normcase(lexical):
        raise ToolError("Use the actual project directory, not a symlink or junction.")
    if not os.path.isdir(base):
        raise ToolError("root must be an existing project directory.")
    if Path(base).parent == Path(base) or within(os.path.realpath(HOME), base):
        raise ToolError("Choose a specific project, not a disk, home, or an ancestor of home.")

    state = os.path.realpath(STATE_DIR)
    cache = os.path.join(state, "smart-context")
    # Private state can be inside portable installations. Refuse such a broad
    # project rather than depositing generated state into its source tree.
    # NCODEX_CONFIG may be a custom file in the parent of several projects;
    # that does not turn its sibling directories into private configuration.
    config = os.path.realpath(CONFIG_PATH)
    config_dir = os.path.dirname(config)
    if within(base, state) or within(cache, base) or base == config_dir:
        raise ToolError("Select a project separate from the Ncodex configuration and index cache.")
    if os.path.normcase(os.path.realpath(cache)) != os.path.normcase(cache):
        raise ToolError("The private Smart Context cache must not be a symlink or junction.")

    def authorized(path):
        # A live Settings change replaces WS. Reject the entire pending result,
        # not just the next file, if its workspace policy ceased to be current.
        if WS is not ws:
            raise PermissionError("Workspace rules changed. Retry the query.")
        try:
            current = ws.resolve(path, write=False)
        except ToolError as exc:
            raise PermissionError("Outside the current readable workspace.") from exc
        if not within(current, base) or within(current, state) or current == config:
            raise PermissionError("Outside the current project.")
        return current

    try:
        from core.smart_context import smart_context, eligible_directory
        # Apply traversal exclusions even when the caller names a subproject
        # inside an excluded directory of the workspace.
        parents = [r for r in ws.roots if within(base, r)]
        if parents:
            relative = Path(os.path.relpath(base, min(parents, key=len)))
            if any(not eligible_directory(part) for part in relative.parts):
                raise ToolError("Project is inside an excluded directory.")
        result = smart_context(root=base, query=query.strip(), cache_dir=cache,
                               resolve=authorized, max_chars=min(budget, _out_limit()), limit=count)
    except ValueError as exc:
        raise ToolError(str(exc)) from exc
    except ImportError as exc:
        raise ToolError("Smart Context is unavailable in this installation; use search_text / file_outline.") from exc
    if WS is not ws:
        raise ToolError("Workspace rules changed. Retry the query.")
    return result

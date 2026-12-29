from typing import Callable


def build_live_tools(raw_tools: dict[str, Callable]) -> dict[str, Callable]:
    """Compress 63 granular tools into 16 clean domain tools for Gemini Live.

    Preserves every underlying function and safety gate in `raw_tools`.
    Any future tool added to `raw_tools` that isn't grouped here is passed through automatically.
    """
    handled: set[str] = set()

    def _call(name: str, **kwargs) -> str:
        fn = raw_tools.get(name)
        if not fn:
            return f"Tool '{name}' is not available."
        return str(fn(**kwargs))

    def _mark(*names: str) -> None:
        handled.update(names)

    # 1. Audio & Media (5 -> 1)
    _mark("get_volume", "set_volume", "change_volume", "set_mute", "media_control")

    def audio_control(
        action: str,
        level: int = 50,
        delta: int = 10,
        muted: bool = True,
        media_action: str = "",
    ) -> str:
        """Control system volume, mute, or media playback.

        Args:
            action: One of: get_volume, set_volume, change_volume, set_mute, media, play_pause, next, previous, stop
            level: Target volume 0-100 (for set_volume)
            delta: Relative volume change like 10 or -10 (for change_volume)
            muted: True to mute, False to unmute (for set_mute)
            media_action: Media command when action='media' (play_pause, next, previous, stop)
        """
        act = action.strip().lower()
        if act in ("get", "get_volume"):
            return _call("get_volume")
        if act in ("set", "set_volume"):
            return _call("set_volume", level=int(level))
        if act in ("change", "change_volume", "up", "down"):
            d = int(delta)
            if act == "down" and d > 0:
                d = -d
            return _call("change_volume", delta=d)
        if act in ("mute", "unmute", "set_mute"):
            flag = False if act == "unmute" else (True if act == "mute" else bool(muted))
            return _call("set_mute", muted=flag)
        if act == "media":
            return _call("media_control", action=media_action or "play_pause")
        if act in ("play_pause", "play", "pause", "next", "previous", "prev", "stop"):
            return _call("media_control", action=act)
        return f"Unknown audio_control action '{action}'."

    # 2. System, Apps & Keyboard (7 -> 1)
    _mark("open_app", "close_app", "open_website", "set_brightness", "lock_pc", "type_text", "press_key")

    def system_control(
            action: str,
            target: str = "",
            level: int = 50,
            press_enter: bool = False,
            count: int = 1,
    ) -> str:
        """Open/close apps, open websites, set brightness, lock PC, type text, or press any key/shortcut.

        Args:
            action: One of: open_app, close_app, open_website, set_brightness, lock_pc, type_text, press_key
            target: App name, URL, text to type, or key/combo like 'enter', 'ctrl+s', 'alt+tab', 'win+d'
            level: Brightness percentage 0-100 (for set_brightness)
            press_enter: Press Enter right after typing (for type_text)
            count: How many times to press the key, 1-20 (for press_key)
        """
        act = action.strip().lower()
        if act == "open_app":
            return _call("open_app", name=target)
        if act == "close_app":
            return _call("close_app", name=target)
        if act == "open_website":
            return _call("open_website", url=target)
        if act == "set_brightness":
            return _call("set_brightness", level=int(level))
        if act == "lock_pc":
            return _call("lock_pc")
        if act == "type_text":
            return _call("type_text", text=target, press_enter=bool(press_enter))
        if act in ("press_key", "hotkey", "shortcut", "key"):
            return _call("press_key", keys=target, count=int(count))
        return f"Unknown system_control action '{action}'."

    # 3. PC Diagnostics, Time & Math (4 -> 1)
    _mark("get_pc_stats", "top_resource_hogs", "get_current_time", "calculate")

    def pc_diagnostics(
        action: str,
        metric: str = "ram",
        count: int = 5,
        expression: str = "",
    ) -> str:
        """Check PC stats, top RAM/CPU hogs, current time, or evaluate a math expression.

        Args:
            action: One of: stats, resource_hogs, time, calculate
            metric: 'ram' or 'cpu' (for resource_hogs)
            count: Number of top apps 1-10 (for resource_hogs)
            expression: Math expression to evaluate (for calculate)
        """
        act = action.strip().lower()
        if act in ("stats", "pc_stats", "get_pc_stats"):
            return _call("get_pc_stats")
        if act in ("resource_hogs", "hogs", "top_resource_hogs"):
            return _call("top_resource_hogs", metric=metric, count=int(count))
        if act in ("time", "current_time", "get_current_time"):
            return _call("get_current_time")
        if act in ("calculate", "calc", "math"):
            return _call("calculate", expression=expression)
        return f"Unknown pc_diagnostics action '{action}'."

    # 4. Files & Clipboard (5 -> 1)
    _mark("find_files", "read_file", "organize_downloads", "read_clipboard", "copy_to_clipboard")

    def files_clipboard(
        action: str,
        query: str = "",
        path: str = "",
        text: str = "",
        location: str = "all",
        max_lines: int = 120,
    ) -> str:
        """Search or read local files, sort Downloads, or read/copy the Windows clipboard.

        Args:
            action: One of: find_files, read_file, organize_downloads, read_clipboard, copy_to_clipboard
            query: Partial filename (for find_files)
            path: Full local file path (for read_file)
            text: Exact text to copy (for copy_to_clipboard)
            location: all, projects, desktop, downloads, or documents (for find_files)
            max_lines: Max lines to read (for read_file)
        """
        act = action.strip().lower()
        if act == "find_files":
            return _call("find_files", query=query, location=location)
        if act == "read_file":
            return _call("read_file", path=path, max_lines=int(max_lines))
        if act == "organize_downloads":
            return _call("organize_downloads")
        if act == "read_clipboard":
            return _call("read_clipboard")
        if act == "copy_to_clipboard":
            return _call("copy_to_clipboard", text=text)
        return f"Unknown files_clipboard action '{action}'."

    # 5. Web, Search, Weather & Research (6 -> 1)
    _mark("live_search", "search_google", "search_youtube", "wikipedia_summary", "get_weather", "deep_research")

    def web_lookup(action: str, query: str, focus: str = "") -> str:
        """Search the web, Google, YouTube, Wikipedia, check weather, or run deep research.

        Args:
            action: One of: live_search, google, youtube, wikipedia, weather, deep_research
            query: Search query, topic, or city name
            focus: Optional focus angle (for deep_research)
        """
        act = action.strip().lower()
        if act in ("live_search", "search"):
            return _call("live_search", query=query)
        if act in ("google", "search_google"):
            return _call("search_google", query=query)
        if act in ("youtube", "search_youtube"):
            return _call("search_youtube", query=query)
        if act in ("wikipedia", "wiki", "wikipedia_summary"):
            return _call("wikipedia_summary", topic=query)
        if act in ("weather", "get_weather"):
            return _call("get_weather", city=query)
        if act in ("deep_research", "research"):
            return _call("deep_research", topic=query, focus=focus)
        return f"Unknown web_lookup action '{action}'."

    # 6. Memory & Quick Notes (5 -> 1)
    _mark("add_note", "read_notes", "remember_fact", "recall_facts", "forget_fact")

    def memory_notes(
        action: str,
        key: str = "",
        value: str = "",
        text: str = "",
        query: str = "",
    ) -> str:
        """Save or read quick notes, or remember, recall, and forget personal facts.

        Args:
            action: One of: add_note, read_notes, remember, recall, forget
            key: Fact key (for remember or forget)
            value: Fact value (for remember)
            text: Note text (for add_note)
            query: Optional filter (for recall)
        """
        act = action.strip().lower()
        if act == "add_note":
            return _call("add_note", text=text or value)
        if act == "read_notes":
            return _call("read_notes")
        if act in ("remember", "remember_fact"):
            return _call("remember_fact", key=key, value=value or text)
        if act in ("recall", "recall_facts"):
            return _call("recall_facts", query=query or key)
        if act in ("forget", "forget_fact"):
            return _call("forget_fact", key=key or query)
        return f"Unknown memory_notes action '{action}'."

    # 7. Reminders & Persistent Scheduler (4 -> 1)
    _mark("set_reminder", "schedule_task", "list_scheduled_tasks", "cancel_scheduled_task")

    def scheduler_control(
        action: str,
        message: str = "",
        name: str = "",
        task_type: str = "reminder",
        target: str = "",
        minutes: float = 0.0,
        at_time: str = "",
        repeat: str = "once",
        identifier: str = "",
    ) -> str:
        """Set reminders, schedule recurring PC tasks, or list and cancel scheduled tasks.

        Args:
            action: One of: remind, schedule, list, cancel
            message: Reminder text (for remind)
            name: Short task label (for schedule)
            task_type: reminder, open_website, open_app, or close_app (for schedule)
            target: Reminder text, URL, or app name (for schedule)
            minutes: Delay in minutes from now
            at_time: Clock time like '19:30' or '7:30 PM'
            repeat: once, hourly, or daily (for schedule)
            identifier: Task ID, partial name, or 'all' (for cancel)
        """
        act = action.strip().lower()
        if act in ("remind", "set_reminder"):
            return _call("set_reminder", message=message or target or name, minutes=float(minutes), at_time=at_time)
        if act in ("schedule", "schedule_task"):
            return _call(
                "schedule_task",
                name=name or (message or target)[:30],
                task_type=task_type,
                target=target or message,
                at_time=at_time,
                minutes=float(minutes),
                repeat=repeat,
            )
        if act in ("list", "list_scheduled_tasks"):
            return _call("list_scheduled_tasks")
        if act in ("cancel", "cancel_scheduled_task"):
            return _call("cancel_scheduled_task", identifier=identifier or name or target)
        return f"Unknown scheduler_control action '{action}'."

    # 8. Study Partner & Viva (5 -> 1)
    _mark(
        "prepare_study_notes",
        "start_viva",
        "save_viva_report",
        "get_study_progress",
        "create_practice_problems",
    )

    def study_partner(
        action: str,
        topic: str = "",
        style: str = "exam_notes",
        source_file: str = "",
        count: int = 5,
        difficulty: str = "medium",
        language: str = "python",
        score: int = 0,
        max_score: int = 10,
        strengths: str = "",
        weak_areas: str = "",
        revision_plan: str = "",
    ) -> str:
        """Prepare study notes, run or save oral vivas, create practice drills, or check study progress.

        Args:
            action: One of: notes, start_viva, save_viva, progress, practice
            topic: Subject or chapter name
            style: exam_notes, cheat_sheet, feynman_explain, or viva_prep (for notes)
            source_file: Optional local syllabus/notes path (for notes)
            count: Number of viva questions or practice problems (default 5)
            difficulty: easy, medium, hard, or exam (for start_viva)
            language: Programming language for practice problems (default python)
            score: Viva points earned (for save_viva)
            max_score: Viva max points (for save_viva)
            strengths: Concepts explained well (for save_viva)
            weak_areas: Missed keywords or gaps (for save_viva)
            revision_plan: Concrete next revision steps (for save_viva)
        """
        act = action.strip().lower()
        if act in ("notes", "prepare_study_notes"):
            return _call("prepare_study_notes", topic=topic, style=style, source_file=source_file)
        if act in ("start_viva", "viva"):
            return _call("start_viva", topic=topic, num_questions=int(count), difficulty=difficulty)
        if act in ("save_viva", "save_viva_report"):
            return _call(
                "save_viva_report",
                topic=topic,
                score=int(score),
                max_score=int(max_score),
                strengths=strengths,
                weak_areas=weak_areas,
                revision_plan=revision_plan,
            )
        if act in ("progress", "get_study_progress"):
            return _call("get_study_progress")
        if act in ("practice", "create_practice_problems"):
            return _call("create_practice_problems", topic=topic, count=int(count), language=language)
        return f"Unknown study_partner action '{action}'."

    # 9. Online Lecture Recorder & Notes (6 -> 1)
    _mark(
        "start_lecture_recording",
        "capture_lecture_slide",
        "lecture_status",
        "stop_lecture_and_summarize",
        "summarize_lecture_file",
        "get_last_lecture_notes",
    )

    def lecture_manager(
        action: str,
        subject: str = "College Lecture",
        topic: str = "",
        note: str = "",
        file_path: str = "",
    ) -> str:
        """Record online lectures from system audio, capture slides, summarize audio/video files, or read last notes.

        Args:
            action: One of: start, slide, status, stop_and_summarize, summarize_file, last_notes
            subject: Subject name (for start or summarize_file)
            topic: Optional chapter or topic name
            note: Short slide label (for slide)
            file_path: Full path to a saved lecture file (for summarize_file)
        """
        act = action.strip().lower()
        if act in ("start", "start_lecture_recording"):
            return _call("start_lecture_recording", subject=subject, topic=topic)
        if act in ("slide", "capture_slide", "capture_lecture_slide"):
            return _call("capture_lecture_slide", note=note)
        if act in ("status", "lecture_status"):
            return _call("lecture_status")
        if act in ("stop", "stop_and_summarize", "stop_lecture_and_summarize"):
            return _call("stop_lecture_and_summarize")
        if act in ("summarize_file", "summarize_lecture_file"):
            return _call("summarize_lecture_file", file_path=file_path, subject=subject, topic=topic)
        if act in ("last_notes", "get_last_lecture_notes"):
            return _call("get_last_lecture_notes")
        return f"Unknown lecture_manager action '{action}'."

    # 10. Webcam Gestures & Air Mouse (4 -> 1)
    _mark("start_gestures", "stop_gestures", "open_gesture_settings", "configure_gestures")

    def gesture_control(
        action: str,
        profile: str = "",
        gesture: str = "",
        mapped_action: str = "",
        hold_seconds: float = -1.0,
    ) -> str:
        """Start, stop, open settings for, or configure webcam hand gestures and Air Mouse.

        Args:
            action: One of: start, stop, settings, configure
            profile: media, air_mouse, or slides (for start or configure)
            gesture: Gesture name like Open_Palm or Thumb_Up (for configure)
            mapped_action: Target action like play_pause or volume_up (for configure)
            hold_seconds: Hold duration in seconds 0.15-1.5 (for configure)
        """
        act = action.strip().lower()
        if act in ("start", "start_gestures"):
            return _call("start_gestures", profile=profile)
        if act in ("stop", "stop_gestures"):
            return _call("stop_gestures")
        if act in ("settings", "open_gesture_settings"):
            return _call("open_gesture_settings")
        if act in ("configure", "configure_gestures"):
            return _call(
                "configure_gestures",
                profile=profile,
                gesture=gesture,
                action=mapped_action,
                hold_seconds=float(hold_seconds),
            )
        return f"Unknown gesture_control action '{action}'."

    # 11. Developer Builder & Scripts (5 -> 1)
    _mark("build_project", "edit_last_build", "scaffold_project", "run_python_script", "create_file")

    def dev_workspace(
        action: str,
        description: str = "",
        project_name: str = "",
        project_type: str = "auto",
        instruction: str = "",
        stack: str = "python",
        open_in_pycharm: bool = True,
        script_path: str = "",
        args: str = "",
        timeout: int = 15,
        filename: str = "",
        content: str = "",
    ) -> str:
        """Build or edit web/app projects, scaffold new repos, run Python scripts, or create files.

        Args:
            action: One of: build, edit_build, scaffold, run_script, create_file
            description: What to build or scaffold
            project_name: Project folder name
            project_type: auto, website, game, or app (for build)
            instruction: Changes to apply (for edit_build)
            stack: Tech stack like python, fastapi, html (for scaffold)
            open_in_pycharm: Open scaffolded project in PyCharm (for scaffold)
            script_path: Path to .py script (for run_script)
            args: CLI arguments string (for run_script)
            timeout: Max seconds for script execution (for run_script)
            filename: File path/name (for create_file)
            content: File text content (for create_file)
        """
        act = action.strip().lower()
        if act in ("build", "build_project"):
            return _call(
                "build_project",
                description=description,
                project_type=project_type,
                project_name=project_name,
            )
        if act in ("edit_build", "edit_last_build"):
            return _call("edit_last_build", instruction=instruction or description, project_name=project_name)
        if act in ("scaffold", "scaffold_project"):
            return _call(
                "scaffold_project",
                project_name=project_name,
                stack=stack,
                description=description,
                open_in_pycharm=bool(open_in_pycharm),
            )
        if act in ("run_script", "run_python_script"):
            return _call("run_python_script", script_path=script_path, args=args, timeout=int(timeout))
        if act == "create_file":
            return _call("create_file", filename=filename, content=content)
        return f"Unknown dev_workspace action '{action}'."

    # 12. Git Operations (3 -> 1)
    _mark("git_status", "git_diff", "git_commit")

    def git_control(action: str, project: str = "ai-assistant", message: str = "") -> str:
        """Check git status, inspect git diff, or commit changes for a project inside D:\\Projects.

        Args:
            action: One of: status, diff, commit
            project: Project folder name (default 'ai-assistant')
            message: Commit message (required when action='commit')
        """
        act = action.strip().lower()
        if act in ("status", "git_status"):
            return _call("git_status", project=project)
        if act in ("diff", "git_diff"):
            return _call("git_diff", project=project)
        if act in ("commit", "git_commit"):
            return _call("git_commit", message=message, project=project)
        return f"Unknown git_control action '{action}'."

    # 13. Message Drafting (2 -> 1)
    _mark("draft_email", "draft_whatsapp")

    def draft_message(channel: str, body: str, subject: str = "", recipient: str = "") -> str:
        """Draft an email or WhatsApp message without sending automatically.

        Args:
            channel: Either 'email' or 'whatsapp'
            body: Main message content
            subject: Email subject line (for email)
            recipient: Email address or phone number
        """
        ch = channel.strip().lower()
        if ch == "email":
            return _call("draft_email", subject=subject, body=body, to=recipient)
        if ch == "whatsapp":
            return _call("draft_whatsapp", message=body, phone=recipient)
        return f"Unknown draft_message channel '{channel}'. Use 'email' or 'whatsapp'."

    routed: dict[str, Callable] = {
        "audio_control": audio_control,
        "system_control": system_control,
        "pc_diagnostics": pc_diagnostics,
        "files_clipboard": files_clipboard,
        "web_lookup": web_lookup,
        "memory_notes": memory_notes,
        "scheduler_control": scheduler_control,
        "study_partner": study_partner,
        "lecture_manager": lecture_manager,
        "gesture_control": gesture_control,
        "dev_workspace": dev_workspace,
        "git_control": git_control,
        "draft_message": draft_message,
    }

    # 14-16. High-frequency standalone tools + automatic passthrough for any future tools
    for name, fn in raw_tools.items():
        if name not in handled:
            routed[name] = fn

    return routed
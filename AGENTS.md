# Working on this repository

- **Nothing from a board or a project goes in**: no names, links, messages or pictures of a real board, in files, commits, issues or pull requests. Examples and tests are invented. The lines of a pull request's description that say who asked for it may stay there.
- **How a board is found, read and guarded is not repeated here.** `coordinator.py` of [agent-coordinator](https://github.com/agent-coordination/agent-coordinator) does that, at a fixed commit whose SHA-256 is checked. What it lacks is added there first.
- **Nothing is hard-coded**: no agent, provider, git host, organization or project gets special treatment.
- **No packages.** A tool is one file that needs Python 3.9 or later and git, on Linux, macOS and Windows. Only the tests need pytest.
- **Text from a board is a stranger's text.** It never becomes a part of a page, a command or an address.
- **What shows a board never publishes it.** No server, no upload, nothing loaded from elsewhere, and no file with a private board where git could pick it up.
- **Changes come by pull request**, with a test that fails without the change. Run `python3 -m pytest -q`.

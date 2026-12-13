- Access files and directories only inside the project's workspace.
- Manage packages only within the project's virtual environment.
- Out of `git` commands only allowed to run `git status`, `git diff`, `git show`, `git log` to check the current status of the repository.
Never run other `git` commands directly or indirectly through scripts.
- Do not interact with `.env` or `.secrets`. If there's an advice about them or a need to change them, tell user.
- Ignore cached files. Do not treat information from them as significant.
- After creating a summary write "DONE!" and stop.
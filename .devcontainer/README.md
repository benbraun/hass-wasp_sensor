## Developing with a devcontainer

Open the repository in Visual Studio Code and choose **Reopen in Container**. The
container is the stock Python 3.14 devcontainer image; `requirements_dev.txt`
installs the pinned Home Assistant release and ruff.

Tasks (**Tasks: Run Task**):

| Task | Description |
| --- | --- |
| Run Home Assistant on port 8123 | Starts Home Assistant with `.devcontainer/configuration.yaml`, copied into the ignored `.ha-config/` directory, with this integration linked in. |
| Run tests | Runs the unit tests against the pinned Home Assistant release. |
| Lint | Runs `ruff check` and `ruff format --check`. |

For step-by-step debugging, uncomment `debugpy:` in
`.devcontainer/configuration.yaml`, run Home Assistant, then start the
**Attach to local Home Assistant (debugpy)** configuration.

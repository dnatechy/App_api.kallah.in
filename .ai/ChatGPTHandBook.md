# API developer handbook

- [Current workspace](project.md)
- [Local commands](docs/build/Commands.md)
- [Hosting compatibility](docs/deployment/Hosting.md)
- [Preserved original README/history](docs/development/Original_Root_README.md)
- [Preserved implementation documents](docs/development/implementation/)

Developer code has moved into `.ai/`; runtime API application code and its
authorization/financial rules remain unchanged. Tests must retain their assertions,
production denial guards and owned-disposable-database requirements.

Current [folder checkpoint](docs/checkpoints/Folder_Reorganization_Checkpoint.md)
records tests, preserved environment backup and dirty rollback worktrees.

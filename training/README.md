# training/

Everything that runs on the PC rather than the board, inside one Docker image so TensorFlow,
piper and friends stay off the host.

- `just train-image` builds the image (`nabu-train`); `requirements.lock` is its `pip freeze`.
- `just train-run CMD...` runs a command in it with the repo mounted at `/repo`.
- `just golden` regenerates the frontend tables (`frontend_dump.cc`), the reference vectors in
  `tests/data/` and the committed model exports — all from synthetic audio and public models.

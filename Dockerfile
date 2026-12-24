# One small image for everything: the game, the editor, stats, backups, the terminal player.
# Game data never lives in the image: /data (databases), /config (settings) and /backups are mounted.
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONUTF8=1 \
    LANG=C.UTF-8 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app
COPY pyproject.toml ./
COPY roleplay ./roleplay
RUN pip install .
COPY cast.example.json roleplay.config.example.json roleplay.config.multi.example.json /app/examples/

VOLUME ["/data", "/config", "/backups"]

# Pick the tool with the first argument: roleplay.live_demo, roleplay.characters, roleplay.stats,
# roleplay.backup, roleplay.smoke
ENTRYPOINT ["python", "-m"]
CMD ["roleplay.live_demo", "--help"]

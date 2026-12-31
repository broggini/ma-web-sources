# Music Assistant server with the Web Sources provider built in.
# Build arguments default to the versions this repository was last tested with.
ARG MA_VERSION=2.10.5
FROM ghcr.io/music-assistant/server:${MA_VERSION}
ARG YTDLP_VERSION=2026.10.21
RUN uv pip install --no-cache "yt-dlp==${YTDLP_VERSION}"
COPY provider /tmp/newpipe
# Ask Python for the path: it contains the Python version, which changes between releases.
RUN python -c "import importlib.util, pathlib, shutil; \
p = pathlib.Path(importlib.util.find_spec('music_assistant').origin).parent / 'providers' / 'newpipe'; \
shutil.copytree('/tmp/newpipe', p); print('installed to', p)" && rm -r /tmp/newpipe

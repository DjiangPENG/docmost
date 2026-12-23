FROM debian:bookworm-slim
RUN apt-get update && apt-get install -y --no-install-recommends xvfb wget ca-certificates libgtk-3-0 libnss3 libasound2 libgbm1 && rm -rf /var/lib/apt/lists/*
ARG DRAWIO_VERSION=24.0.4
RUN wget -q -O /tmp/drawio.deb "https://github.com/jgraph/drawio-desktop/releases/download/v${DRAWIO_VERSION}/drawio-amd64-${DRAWIO_VERSION}.deb" && apt-get update && apt-get install -y /tmp/drawio.deb xvfb && rm -rf /var/lib/apt/lists/* /tmp/drawio.deb
WORKDIR /app
COPY render_server.py mcp_diagram.py /app/
ENV PORT=8082
EXPOSE 8082
CMD ["python3", "/app/render_server.py"]

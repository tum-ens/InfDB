# Minimal image with `tc` (iproute2); run with --net container:<name> --cap-add NET_ADMIN.
FROM debian:bookworm-slim
RUN apt-get update && apt-get install -y --no-install-recommends iproute2 && rm -rf /var/lib/apt/lists/*
ENTRYPOINT ["tc"]

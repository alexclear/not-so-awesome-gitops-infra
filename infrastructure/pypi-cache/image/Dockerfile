# Internal devpi-server image build recipe
#
# This image is built and pushed to registry.spbnix.com/infra/devpi-server:6.11.0-py312
# because the official docker.io/devpi/devpi-server image is not available.
#
# Build and push:
#   podman build -t registry.spbnix.com/infra/devpi-server:6.11.0-py312 .
#   podman push registry.spbnix.com/infra/devpi-server:6.11.0-py312
#
FROM python:3.12-slim

RUN pip install --no-cache-dir devpi-server==6.11.0

EXPOSE 3141

CMD ["devpi-server", "--serverdir", "/devpi", "--host", "0.0.0.0", "--port", "3141"]

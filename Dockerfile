FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

RUN apt-get update && apt-get install -y --no-install-recommends \
    curl \
    ca-certificates \
    && curl -fsSL https://deb.nodesource.com/setup_20.x | bash - \
    && apt-get install -y --no-install-recommends nodejs \
    && apt-get clean \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --create-home --shell /bin/bash runner

WORKDIR /workspace
COPY runner.py /opt/fire_azim/runner.py
RUN chown -R runner:runner /workspace /opt/fire_azim

USER runner

ENTRYPOINT ["python3", "/opt/fire_azim/runner.py"]
# syntax=docker/dockerfile:1
ARG AIRFLOW_VERSION=3.4.0
ARG PYTHON_VERSION=3.12
FROM apache/airflow:${AIRFLOW_VERSION}-python${PYTHON_VERSION}

ARG AIRFLOW_VERSION
ARG PYTHON_VERSION

# Slow or unstable connections: wait longer, retry more. The pip cache mount survives failed
# builds, so a retry continues instead of downloading everything again.
ENV PIP_DEFAULT_TIMEOUT=120 \
    PIP_RETRIES=10 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

# Airflow's official constraints pin every dependency so nothing can break the scheduler.
ADD --chown=airflow:root \
    https://raw.githubusercontent.com/apache/airflow/constraints-${AIRFLOW_VERSION}/constraints-${PYTHON_VERSION}.txt \
    /opt/app/constraints.txt

# 1) Dependencies only, from pyproject.toml. This layer is rebuilt only when the dependency
#    list changes, not on every code change.
COPY --chown=airflow:root pyproject.toml README.md /opt/app/
RUN --mount=type=cache,target=/home/airflow/.cache/pip,uid=50000,gid=0 \
    python -c "import tomllib; d = tomllib.load(open('/opt/app/pyproject.toml', 'rb')); \
print('\n'.join(d['project']['dependencies']))" > /tmp/requirements.txt \
 && pip install "apache-airflow==${AIRFLOW_VERSION}" hatchling -r /tmp/requirements.txt \
      --constraint /opt/app/constraints.txt

# 2) The platform itself: no downloads.
COPY --chown=airflow:root src /opt/app/src
RUN pip install --no-cache-dir --no-deps --no-build-isolation /opt/app

COPY --chown=airflow:root conf /opt/app/conf
COPY --chown=airflow:root dags /opt/airflow/dags

ENV ETHHEALTH_SOURCES_FILE=/opt/app/conf/sources.yaml \
    ETHHEALTH_REFERENCE_DIR=/opt/app/conf/reference

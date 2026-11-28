# Same OS family as the AWS hosts (Amazon Linux 2023), built for arm64 (Graviton / t4g).
FROM public.ecr.aws/amazonlinux/amazonlinux:2023 AS base
RUN dnf install -y python3.11 python3.11-pip tzdata shadow-utils \
 && dnf clean all && rm -rf /var/cache/dnf \
 && useradd --create-home --uid 1000 brief
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PATH=/opt/venv/bin:$PATH BRIEF_HOME=/data/runs TZ=Europe/Berlin
RUN python3.11 -m venv /opt/venv && /opt/venv/bin/pip install --no-cache-dir --upgrade pip
WORKDIR /app
COPY pyproject.toml README.md ./
COPY src ./src

# Runtime image: the package plus the Claude and Gemini API clients, boto3 (SES, S3) and the
# Langfuse SDK (run tracing; off unless its keys are set).
FROM base AS runtime
RUN pip install --no-cache-dir ".[api,gemini,aws,observability]"
USER brief
ENTRYPOINT ["brief"]
CMD ["--help"]

# Test image: same OS and Python, plus the tests.
FROM base AS test
RUN pip install --no-cache-dir -e ".[dev,aws,observability]" pytest-cov
COPY tests ./tests
USER brief
ENV COVERAGE_FILE=/tmp/.coverage
CMD ["pytest", "--cov=brief", "-p", "no:cacheprovider"]

# UI tests: the email rendered by Chromium at phone, tablet and desktop widths (Playwright).
# Playwright's own Linux image ships Chromium and its system libraries; Amazon Linux is not a
# supported Playwright host. This stage only renders HTML, so the OS difference does not matter.
FROM mcr.microsoft.com/playwright/python:v1.49.0-noble AS uitest
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 UI_ARTIFACTS=/artifacts UI_TESTS_REQUIRED=1
WORKDIR /app
COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install --no-cache-dir --break-system-packages . pytest playwright==1.49.0
COPY tests ./tests
USER pwuser
CMD ["pytest", "-q", "tests/ui", "-p", "no:cacheprovider"]

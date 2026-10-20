# Deterministic fixture website (test/demo profile only). Stdlib Python, no dependencies.
FROM python:3.12.15-slim-bookworm
# /state is shared with the test runners (different UID), so it is world-writable; it only
# holds the scenario name and the canary hit log.
RUN useradd --create-home --uid 10002 fixture \
    && mkdir -p /state && chown fixture:fixture /state && chmod 0777 /state
WORKDIR /fixture
COPY fixtures/site/ /fixture/
USER fixture
EXPOSE 80
CMD ["python", "/fixture/server.py", "--port", "80", "--state-dir", "/state"]

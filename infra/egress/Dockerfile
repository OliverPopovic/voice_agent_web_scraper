# Egress proxy for the crawler: Stripe Smokescreen, pinned release, checksum-verified.
# Smokescreen resolves DNS itself, denies private/loopback/link-local/metadata ranges
# and connects to the address it checked (defeats DNS rebinding).
FROM debian:bookworm-20261005-slim AS download
ARG TARGETARCH
ARG SMOKESCREEN_VERSION=v0.1.0
ARG SMOKESCREEN_SHA256_AMD64=4e1e447449e3cc653dae956208588722b5c8fe8ce894f633adc756a851d1ec46
ARG SMOKESCREEN_SHA256_ARM64=f15ddd0dc2b2cbc6d7318f441928939eb9bedfab2a1881508af3096a1e24b7c9
RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates curl \
    && rm -rf /var/lib/apt/lists/*
RUN set -eux; \
    case "${TARGETARCH:-amd64}" in \
      amd64) sha="${SMOKESCREEN_SHA256_AMD64}" ;; \
      arm64) sha="${SMOKESCREEN_SHA256_ARM64}" ;; \
      *) echo "unsupported architecture: ${TARGETARCH}" >&2; exit 1 ;; \
    esac; \
    url="https://github.com/stripe/smokescreen/releases/download/${SMOKESCREEN_VERSION}/smokescreen_${SMOKESCREEN_VERSION}_linux_${TARGETARCH:-amd64}.tar.gz"; \
    curl -fsSL -o /tmp/smokescreen.tgz "$url"; \
    echo "${sha}  /tmp/smokescreen.tgz" | sha256sum -c -; \
    mkdir -p /tmp/smokescreen; \
    tar -xzf /tmp/smokescreen.tgz -C /tmp/smokescreen; \
    install -m 0755 "$(find /tmp/smokescreen -type f -name smokescreen | head -n 1)" /usr/local/bin/smokescreen

FROM debian:bookworm-20261005-slim
COPY --from=download /usr/local/bin/smokescreen /usr/local/bin/smokescreen
COPY infra/egress/entrypoint.sh /usr/local/bin/egress-entrypoint
# Backstop against Windows line endings in the entrypoint.
RUN sed -i 's/\r$//' /usr/local/bin/egress-entrypoint \
    && chmod 0755 /usr/local/bin/egress-entrypoint \
    && mkdir -p /etc/smokescreen && chown nobody:nogroup /etc/smokescreen
USER nobody
EXPOSE 4750
ENTRYPOINT ["/usr/local/bin/egress-entrypoint"]

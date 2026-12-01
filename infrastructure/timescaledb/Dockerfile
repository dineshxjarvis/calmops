FROM postgres:17.12-trixie@sha256:e711be2c7ff64c9eb8883fc87571621be6caa2f943d825a49e5d20ac5b0221d7 AS package-preflight

ARG TS_VERSION=2.32.1~debian13-1712
ARG TS_KEY_FINGERPRINT

ENV LANG=en_US.utf8

COPY archive-keyring.gpg /usr/share/keyrings/timescale-archive.gpg

RUN set -eux; \
    test "$TS_KEY_FINGERPRINT" = '0641009A8366FDE4444A7B62E7391C94080429FF'; \
    pg_before="$(dpkg-query -W -f='${Version}' postgresql-17)"; \
    postgres_path_before="$(readlink -f "$(command -v postgres)")"; \
    postgres_version_before="$(postgres --version)"; \
    pg_config_path_before="$(readlink -f "$(command -v pg_config)")"; \
    libc_before="$(dpkg-query -W -f='${Version}' libc6)"; \
    test "$pg_before" = '17.12-1.pgdg13+1'; \
    apt-get update; \
    apt-get install -y --no-install-recommends ca-certificates gnupg; \
    test "$pg_before" = "$(dpkg-query -W -f='${Version}' postgresql-17)"; \
    test "$postgres_path_before" = "$(readlink -f "$(command -v postgres)")"; \
    test "$postgres_version_before" = "$(postgres --version)"; \
    test "$pg_config_path_before" = "$(readlink -f "$(command -v pg_config)")"; \
    test "$libc_before" = "$(dpkg-query -W -f='${Version}' libc6)"; \
    chmod 0644 /usr/share/keyrings/timescale-archive.gpg; \
    key_records="$(gpg --batch --show-keys --with-colons \
        --with-fingerprint --with-subkey-fingerprint \
        /usr/share/keyrings/timescale-archive.gpg \
        | awk -F: '$1=="pub" {kind="primary"} \
                   $1=="sub" {kind="subkey"} \
                   $1=="fpr" {print kind ":" $10}')"; \
    primary_fingerprint="$(printf '%s\n' "$key_records" \
        | awk -F: '$1=="primary" {print $2; exit}')"; \
    signing_subkey_fingerprint="$(printf '%s\n' "$key_records" \
        | awk -F: '$1=="subkey" {print $2; exit}')"; \
    test "$primary_fingerprint" = \
        '1005FB68604CE9B8F6879CF759F18EDF47F24417'; \
    test "$signing_subkey_fingerprint" = "$TS_KEY_FINGERPRINT"; \
    test "$(printf '%s\n' "$key_records" \
        | awk -F: '$1=="primary" {n++} END {print n+0}')" = '1'; \
    test "$(printf '%s\n' "$key_records" \
        | awk -F: '$1=="subkey" {n++} END {print n+0}')" = '1'; \
    printf '%s\n' \
        'deb [signed-by=/usr/share/keyrings/timescale-archive.gpg] https://packagecloud.io/timescale/timescaledb/debian/ trixie main' \
        > /etc/apt/sources.list.d/timescaledb.list; \
    apt-get update; \
    apt-get -s install --no-install-recommends \
        "timescaledb-2-postgresql-17=$TS_VERSION" \
        "timescaledb-2-loader-postgresql-17=$TS_VERSION" \
        > /tmp/apt-plan.txt; \
    cat /tmp/apt-plan.txt; \
    if grep -Eq '^(Inst|Remv) (postgresql[^ ]*|libc6|libpq[^ ]*)( |:)' \
        /tmp/apt-plan.txt; then \
        echo "Unexpected PostgreSQL, libc, or libpq package change"; \
        exit 1; \
    fi; \
    mkdir -p /tmp/ts-packages; \
    cd /tmp/ts-packages; \
    apt-get download \
        "timescaledb-2-postgresql-17=$TS_VERSION" \
        "timescaledb-2-loader-postgresql-17=$TS_VERSION"; \
    main_deb="$(find . -maxdepth 1 -type f \
        -name 'timescaledb-2-postgresql-17_*.deb' -print)"; \
    loader_deb="$(find . -maxdepth 1 -type f \
        -name 'timescaledb-2-loader-postgresql-17_*.deb' -print)"; \
    test -n "$main_deb"; \
    test -n "$loader_deb"; \
    printf '%s  %s\n' \
        '91e8cd7446f0df52a02735e52fae868cea4f2002aa308dae4094c15193d7e36b' \
        "$main_deb" | sha256sum -c -; \
    printf '%s  %s\n' \
        '5f84d96bf2c0ce4cfef220ff52a986594422845b80aaeaac9ec528e06f097149' \
        "$loader_deb" | sha256sum -c -; \
    apt-get -s install --no-install-recommends --no-remove \
        "$main_deb" "$loader_deb" > /tmp/apt-local-plan.txt; \
    cat /tmp/apt-local-plan.txt; \
    if grep -Eq '^(Inst|Remv) (postgresql[^ ]*|libc6|libpq[^ ]*)( |:)' \
        /tmp/apt-local-plan.txt; then \
        echo "Unexpected local PostgreSQL, libc, or libpq package transaction"; \
        exit 1; \
    fi

FROM package-preflight AS timescaledb

ARG TS_VERSION=2.32.1~debian13-1712

RUN set -eux; \
    pg_before="$(dpkg-query -W -f='${Version}' postgresql-17)"; \
    postgres_path_before="$(readlink -f "$(command -v postgres)")"; \
    postgres_version_before="$(postgres --version)"; \
    pg_config_path_before="$(readlink -f "$(command -v pg_config)")"; \
    libc_before="$(dpkg-query -W -f='${Version}' libc6)"; \
    cd /tmp/ts-packages; \
    main_deb="$(find . -maxdepth 1 -type f \
        -name 'timescaledb-2-postgresql-17_*.deb' -print)"; \
    loader_deb="$(find . -maxdepth 1 -type f \
        -name 'timescaledb-2-loader-postgresql-17_*.deb' -print)"; \
    apt-get install -y --no-install-recommends --no-remove \
        "$main_deb" "$loader_deb"; \
    test "$pg_before" = "$(dpkg-query -W -f='${Version}' postgresql-17)"; \
    test "$postgres_path_before" = "$(readlink -f "$(command -v postgres)")"; \
    test "$postgres_version_before" = "$(postgres --version)"; \
    test "$pg_config_path_before" = "$(readlink -f "$(command -v pg_config)")"; \
    test "$libc_before" = "$(dpkg-query -W -f='${Version}' libc6)"; \
    test "$(dpkg-query -W -f='${Version}' timescaledb-2-postgresql-17)" = \
        "$TS_VERSION"; \
    test "$(dpkg-query -W -f='${Version}' timescaledb-2-loader-postgresql-17)" = \
        "$TS_VERSION"; \
    test "$(getconf GNU_LIBC_VERSION)" = 'glibc 2.41'; \
    locale -a | grep -Fxq 'en_US.utf8'; \
    postgres --version; \
    test -f "$(pg_config --sharedir)/extension/timescaledb.control"; \
    test -f "$(pg_config --pkglibdir)/timescaledb.so"; \
    rm -f /etc/apt/sources.list.d/timescaledb.list \
        /usr/share/keyrings/timescale-archive.gpg \
        /tmp/apt-plan.txt /tmp/apt-local-plan.txt; \
    rm -rf /tmp/ts-packages /var/lib/apt/lists/*

CMD ["postgres", "-c", "shared_preload_libraries=timescaledb"]

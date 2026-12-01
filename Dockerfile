# syntax=docker/dockerfile:1.7

FROM node:22-bookworm AS build
RUN apt-get update && apt-get install -y --no-install-recommends python3 make g++ libx11-dev libxi-dev \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY package.json package-lock.json .npmrc ./
COPY tsconfig.base.json ./
COPY shared/package.json shared/tsconfig.json shared/vitest.config.ts ./shared/
COPY backend/package.json backend/tsconfig.json ./backend/
COPY frontend/package.json frontend/tsconfig.json frontend/vite.config.ts frontend/components.json ./frontend/
COPY e2e/package.json ./e2e/
ENV PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD=1
RUN npm ci
COPY shared ./shared
COPY backend ./backend
COPY frontend ./frontend
RUN npm run build
COPY scripts/nya-gtk-display.c /tmp/nya-native/
RUN gcc -shared -fPIC -O2 -o /tmp/nya-gtk-display.so /tmp/nya-native/nya-gtk-display.c -ldl

FROM debian:bookworm-slim

ENV DEBIAN_FRONTEND=noninteractive \
    LANG=zh_CN.UTF-8 \
    LC_ALL=zh_CN.UTF-8 \
    NODE_ENV=production \
    DATA_DIR=/data \
    PORT=8080 \
    HOST=0.0.0.0 \
    STATIC_DIR=/app/frontend/dist \
    CHROME_BIN=/opt/nya-chromium/chrome \
    PATH=/usr/local/bin:$PATH

COPY --from=node:22-bookworm /usr/local/bin/node /usr/local/bin/node
COPY --from=node:22-bookworm /usr/local/lib/node_modules /usr/local/lib/node_modules

ARG DEBIAN_MIRROR=
RUN set -eux; \
    if [ -n "${DEBIAN_MIRROR}" ]; then \
      if [ -f /etc/apt/sources.list.d/debian.sources ]; then \
        sed -i "s|deb.debian.org|${DEBIAN_MIRROR}|g; s|security.debian.org|${DEBIAN_MIRROR}|g" /etc/apt/sources.list.d/debian.sources; \
      fi; \
      if [ -f /etc/apt/sources.list ]; then \
        sed -i "s|deb.debian.org|${DEBIAN_MIRROR}|g; s|security.debian.org|${DEBIAN_MIRROR}|g" /etc/apt/sources.list; \
      fi; \
    fi; \
    apt-get update && apt-get install -y --no-install-recommends \
      ca-certificates \
      curl \
      wget \
      locales \
      fontconfig \
      fonts-liberation \
      fonts-liberation2 \
      fonts-dejavu-core \
      fonts-noto-cjk \
      fonts-noto-cjk-extra \
      fonts-noto-color-emoji \
      fonts-wqy-microhei \
      fonts-wqy-zenhei \
      fonts-ipafont \
      fonts-nanum \
      fonts-crosextra-carlito \
      fonts-crosextra-caladea \
      fonts-beng-extra \
      fonts-deva-extra \
      fonts-droid-fallback \
      fonts-freefont-ttf \
      fonts-gargi \
      fonts-gubbi \
      fonts-gujr-extra \
      fonts-guru-extra \
      fonts-kacst \
      fonts-kacst-one \
      fonts-kalapi \
      fonts-lao \
      fonts-lklug-sinhala \
      fonts-lohit-beng-assamese \
      fonts-lohit-beng-bengali \
      fonts-lohit-deva \
      fonts-lohit-gujr \
      fonts-lohit-guru \
      fonts-lohit-knda \
      fonts-lohit-mlym \
      fonts-lohit-orya \
      fonts-lohit-taml \
      fonts-lohit-taml-classical \
      fonts-lohit-telu \
      fonts-nakula \
      fonts-navilu \
      fonts-noto-mono \
      fonts-opensymbol \
      fonts-orya-extra \
      fonts-pagul \
      fonts-sahadeva \
      fonts-samyak \
      fonts-sarai \
      fonts-sil-abyssinica \
      fonts-sil-padauk \
      fonts-smc \
      fonts-telu-extra \
      fonts-thai-tlwg \
      fonts-tibetan-machine \
      xvfb \
      x11vnc \
      openbox \
      tint2 \
      xclip \
      webp \
      x11-xserver-utils \
      x11-utils \
      xcvt \
      wmctrl \
      xdotool \
      libxi6 \
      xdg-utils \
      dbus \
      dbus-x11 \
      libnss3 \
      libatk-bridge2.0-0 \
      libgtk-3-0 \
      libx11-xcb1 \
      libxcomposite1 \
      libxdamage1 \
      libxrandr2 \
      libgbm1 \
      libegl1 \
      libgles2 \
      libgl1 \
      libglvnd0 \
      libvulkan1 \
      libasound2 \
      libpangocairo-1.0-0 \
      libcups2 \
      libdrm2 \
      libxshmfence1 \
      libxkbcommon0 \
      libglib2.0-0 \
      libnspr4 \
      libatk1.0-0 \
      libatspi2.0-0 \
      libdbus-1-3 \
      libexpat1 \
      libfontconfig1 \
      libfreetype6 \
      libxcb1 \
      libxext6 \
      libxfixes3 \
      libxi6 \
      libxrender1 \
      libxtst6 \
      libatomic1 \
      procps \
      python3 \
      xz-utils \
      zstd \
      passwd \
      xauth \
      iptables \
    && apt-get clean \
    && rm -rf /var/lib/apt/lists/*

# The fonts-* packages from fonts-beng-extra on, together with the Ubuntu
# family (not in Debian), are the default font set of an Ubuntu desktop, which
# detectors expect from a Linux browser.
ARG UBUNTU_MIRROR=archive.ubuntu.com
RUN set -eux; \
    deb=fonts-ubuntu_0.869+git20240321-0ubuntu1_all.deb; \
    curl -fsSL --retry 3 -o "/tmp/${deb}" "http://${UBUNTU_MIRROR}/ubuntu/pool/main/f/fonts-ubuntu/${deb}"; \
    echo "52c09a231239029c0b53167d7dffd0c9d6a714d5eaf83e758fc15c9718e3b653  /tmp/${deb}" | sha256sum -c -; \
    dpkg -i "/tmp/${deb}"; \
    rm -f "/tmp/${deb}"

COPY config/fonts.conf /etc/fonts/conf.d/99-nya.conf
COPY config/fonts-windows-aliased.conf /etc/nya/fonts-windows-aliased.conf
RUN fc-cache -f && FONTCONFIG_FILE=/etc/nya/fonts-windows-aliased.conf fc-cache -f

# Real Windows fonts when third_party/assets has them (licensed, kept in the
# private nya-browser-assets repository; see scripts/fetch-assets.sh).
# Only Windows-emulated sessions see them, via FONTCONFIG_FILE.
COPY config/fonts-windows.conf /etc/nya/fonts-windows.conf
RUN --mount=type=bind,source=third_party,target=/tmp/nya-third-party \
    set -eu; \
    src=/tmp/nya-third-party/assets/windows-fonts; \
    if ls "$src"/*.tt[fc] >/dev/null 2>&1; then \
      mkdir -p /opt/nya/winfonts; \
      find "$src" -maxdepth 1 -type f \( -iname '*.ttf' -o -iname '*.ttc' -o -iname '*.otf' \) -exec cp {} /opt/nya/winfonts/ \; ; \
      chmod 0644 /opt/nya/winfonts/*; \
      FONTCONFIG_FILE=/etc/nya/fonts-windows.conf fc-cache -f; \
      echo "windows fonts: $(ls /opt/nya/winfonts | wc -l)"; \
    else \
      echo "windows fonts: none"; \
    fi

# Sessions run with LC_ALL=<chrome language>.UTF-8; a missing locale drops glibc
# to ASCII and Chrome crashes pasting non-ASCII file paths.
COPY shared/src/languages.ts /tmp/nya-languages.ts
RUN set -eux; \
    : > /etc/locale.gen; \
    for loc in zh_CN.UTF-8 $(grep -oE "posix: '[^']+'" /tmp/nya-languages.ts | cut -d"'" -f2 | sort -u); do \
      name="${loc%%.*}"; \
      if [ -f "/usr/share/i18n/locales/${name}" ]; then echo "${name}.UTF-8 UTF-8" >> /etc/locale.gen; \
      else echo "skip ${loc}: no glibc source"; fi; \
    done; \
    sort -u -o /etc/locale.gen /etc/locale.gen; \
    locale-gen; \
    rm -f /tmp/nya-languages.ts

WORKDIR /app

ARG NYA_GITHUB_REPO=metolab/nya-browser
ARG CHROMIUM_URL=
COPY browser/VERSION /tmp/CHROMIUM_VERSION
COPY browser/CHROMIUM.sha256 /tmp/CHROMIUM.sha256
COPY browser/TAMPERMONKEY.sha256 /tmp/TAMPERMONKEY.sha256
COPY browser/WIDEVINE.sha256 /tmp/WIDEVINE.sha256
COPY cache/ /tmp/chromium-cache/
COPY scripts/install-chromium.sh /tmp/install-chromium.sh
COPY scripts/install-tampermonkey.sh /tmp/install-tampermonkey.sh
COPY scripts/install-widevine.sh /tmp/install-widevine.sh
RUN --mount=type=secret,id=github_token,required=false \
    CHROMIUM_VERSION="$(tr -d ' \n' < /tmp/CHROMIUM_VERSION)" \
    NYA_GITHUB_REPO="${NYA_GITHUB_REPO}" \
    CHROMIUM_URL="${CHROMIUM_URL}" \
    CHROMIUM_CACHE_DIR=/tmp/chromium-cache \
    GITHUB_TOKEN="$( [ -f /run/secrets/github_token ] && cat /run/secrets/github_token || true )" \
    bash /tmp/install-chromium.sh \
    && TAMPERMONKEY_CACHE_DIR=/tmp/chromium-cache bash /tmp/install-tampermonkey.sh \
    && WIDEVINE_CACHE_DIR=/tmp/chromium-cache bash /tmp/install-widevine.sh \
    && rm -rf /tmp/chromium-cache /tmp/install-chromium.sh /tmp/install-tampermonkey.sh \
          /tmp/install-widevine.sh /tmp/CHROMIUM_VERSION /tmp/CHROMIUM.sha256 \
          /tmp/TAMPERMONKEY.sha256 /tmp/WIDEVINE.sha256 \
    && mkdir -p /data /etc/chromium/policies/managed

COPY third_party/sing-box/VERSION /tmp/SINGBOX_VERSION
COPY third_party/sing-box/SHA256 /tmp/SINGBOX.sha256
COPY scripts/install-singbox.sh /tmp/install-singbox.sh
RUN SINGBOX_VERSION="$(tr -d ' \n' < /tmp/SINGBOX_VERSION)" \
    SINGBOX_PREFIX=/usr/local/bin \
    bash /tmp/install-singbox.sh \
    && rm -f /tmp/install-singbox.sh /tmp/SINGBOX_VERSION /tmp/SINGBOX.sha256

COPY --from=build /app/package.json /app/package.json
COPY --from=build /app/node_modules /app/node_modules
COPY --from=build /app/shared /app/shared
COPY --from=build /app/backend /app/backend
COPY --from=build /app/frontend/dist /app/frontend/dist
COPY --from=build /tmp/nya-gtk-display.so /usr/local/lib/nya-gtk-display.so
COPY scripts/entrypoint.sh /app/entrypoint.sh
RUN chmod +x /app/entrypoint.sh

EXPOSE 8080
VOLUME ["/data"]

ENTRYPOINT ["/app/entrypoint.sh"]

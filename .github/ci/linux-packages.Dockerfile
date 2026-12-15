# Only used for the hosted Linux package gates. Build context contains no checkout.
ARG BASE
FROM $BASE AS runtime
ARG DISTRO
RUN set -eux; \
    case "$DISTRO" in \
      ubuntu) \
        . /etc/os-release; test "$ID:$VERSION_ID" = ubuntu:24.04; \
        test "$(dpkg --print-architecture)" = amd64; \
        test -s /usr/share/keyrings/ubuntu-archive-keyring.gpg; \
        apt-get -o Acquire::AllowInsecureRepositories=false \
          -o Acquire::AllowDowngradeToInsecureRepositories=false -o APT::Update::Error-Mode=any update; \
        DEBIAN_FRONTEND=noninteractive apt-get -o APT::Get::AllowUnauthenticated=false \
          install -y --no-install-recommends \
          ca-certificates python3 xvfb xauth x11-utils openssl lsof \
          fontconfig fonts-dejavu-core fonts-wqy-zenhei util-linux zstd \
          libfontconfig1 libx11-6 libxext6 libxft2 libxrender1 libxss1 zlib1g \
        ;; \
      arch) \
        . /etc/os-release; test "$ID" = arch; \
        pacman -Syu --noconfirm --needed \
          ca-certificates python xorg-server-xvfb xorg-xauth xorg-xdpyinfo \
          xorg-xwininfo xorg-xprop openssl lsof ttf-dejavu wqy-zenhei shadow \
          util-linux zstd libarchive libx11 libxext libxft libxrender libxss fontconfig zlib \
        ;; \
      *) exit 2 ;; \
    esac; \
    test "$(uname -m)" = x86_64; \
    test -n "$(fc-match sans-serif -f '%{family}')"; \
    test -n "$(fc-list ':lang=zh-cn' -f '%{family}')"; \
    useradd --create-home --shell /bin/bash dottttt-ci

FROM runtime AS build
ARG DISTRO
RUN set -eux; \
    case "$DISTRO" in \
      ubuntu) \
        DEBIAN_FRONTEND=noninteractive apt-get -o APT::Get::AllowUnauthenticated=false \
          install -y --no-install-recommends python3-venv python3-tk binutils libpython3.12t64 \
          && test -s /usr/lib/x86_64-linux-gnu/libpython3.12.so.1.0 \
        ;; \
      arch) \
        pacman -S --noconfirm --needed python-pip tk binutils \
        ;; \
      *) exit 2 ;; \
    esac; \
    python3 -IB -m venv /opt/dot-build; \
    /opt/dot-build/bin/python -IB -m pip --isolated --disable-pip-version-check install \
      --only-binary=:all: --no-input --no-cache-dir --index-url https://pypi.org/simple \
      "pyinstaller==6.16.0"; \
    /opt/dot-build/bin/python -IB -c 'import os, platform, sys, tkinter, PyInstaller; assert platform.machine() == "x86_64"; assert sys.version_info[:2] in ({"ubuntu": {(3, 12)}, "arch": {(3, 13), (3, 14)}}[os.environ["DISTRO"]]); assert PyInstaller.__version__ == "6.16.0"; print("CPython", platform.python_version(), "Tk", tkinter.TkVersion, "PyInstaller", PyInstaller.__version__)'

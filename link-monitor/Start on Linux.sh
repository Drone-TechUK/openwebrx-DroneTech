#!/bin/sh
# Starts the RF link monitor on Ubuntu or a Raspberry Pi: right-click this file, then "Run as a Program".
# The first start fetches what is missing, after asking, and makes icons. From then on, use those.

cd "$(dirname "$(readlink -f "$0")")" || exit 1
PATH="$PATH:$HOME/.local/bin:/snap/bin"

ask() {
    printf '%s [Y/n] ' "$1"
    read -r answer || return 1
    case $answer in [nN]*) return 1 ;; esac
}

leave() {
    printf '\nPress Enter to close this window. '
    read -r answer
    exit 1
}

if ! command -v uv >/dev/null; then
    echo "The monitor needs uv, a small program that fetches Python and everything else for it."
    ask "Download uv from astral.sh and install it now?" || leave
    if command -v curl >/dev/null; then
        curl -LsSf https://astral.sh/uv/install.sh | sh
    else
        wget -qO- https://astral.sh/uv/install.sh | sh
    fi
    if ! command -v uv >/dev/null; then
        echo "uv could not be installed. Is this computer on the internet?"
        leave
    fi
fi

# a receiver needs its software, unless there is none here: signals are simulated, or another computer has it
case " $* " in
*" --simulate "* | *" --rtl-tcp"* | *=*:*) ;;
*)
    if ! command -v rtl_tcp >/dev/null; then
        echo "The software for the RTL-SDR is missing."
        ask "Install it now? This asks for your password." && sudo sh -c "apt-get update -qq; apt-get install -y rtl-sdr"
    fi
    ;;
esac

uv run python -m linkmonitor --starter "$@" || leave

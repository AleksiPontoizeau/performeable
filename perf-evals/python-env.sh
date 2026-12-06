# Keep Python packages outside iCloud-managed Documents folders on macOS.
if [ "$(uname -s)" = Darwin ] && [ -z "${UV_PROJECT_ENVIRONMENT:-}" ]; then
    UV_PROJECT_ENVIRONMENT="${XDG_DATA_HOME:-$HOME/.local/share}/performeable/venv"
    export UV_PROJECT_ENVIRONMENT
fi

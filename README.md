# FIRE AZIM — Premium 24/7 Cloud & Device File Hosting Platform

**FIRE AZIM** (`FIRE AZIM · BANGLADESH · HOSTING PLATFORM`) is a production-oriented hosting control panel featuring a pure black and neon-red glassmorphic interface, real backend authentication, isolated Python/Node.js runtime supervision, live WebSocket console streaming, sandboxed file management, GitHub OAuth project imports, Railway Cloud service orchestration, and an Android Termux companion agent.

---

## Key Features

- **Real Authentication & Security**: Salted password hashing, database-tracked sessions, CSRF protection, login rate limiting, Fernet-encrypted credentials/environment variables, and strict path-traversal protection.
- **Multi-Runtime Execution**:
  - **Local Isolated Runtime** (`runtime/runner.py`): Runs Python and Node.js apps outside the Flask web process with resource limits and live `psutil` CPU/RAM telemetry.
  - **Railway Cloud Runtime** (`backend/railway_manager.py`): Connects via official Railway GraphQL v2 API (`https://backboard.railway.com/graphql/v2`) to list services, deploy, stop, restart, and fetch real deployment logs.
  - **Termux Remote Agent** (`runtime/termux_agent.py`): Connects Android Termux nodes using one-time pairing tokens, Bearer authentication, automatic reconnection, and real-time log shipping.
- **Live Console Monitor**: Real stdout/stderr streaming over WebSockets (`Flask-SocketIO`) with timestamps, color-coded severity (`INFO`, `SUCCESS`, `WARNING`, `ERROR`), auto-scroll, Copy, Copy All, Clear, and Download Logs.
- **File Manager & Addons**: Upload, create, rename, delete, download, inline edit, select Main File, and install `pip` / `npm` dependencies with explicit approval.
- **Backups**: Create, list, restore (with zip-slip protection), download, and delete ZIP snapshots stored separately from live project files.

---

## Local Setup (Termux / Linux / macOS)

1. **Install system prerequisites**:
   - Python 3.11+ and Node.js 20+ (optional for Node.js runtimes)
   - On Android Termux:
     ```bash
     pkg update -y && pkg install -y python nodejs git clang libjpeg-turbo libcrypt openssl
     ```
2. **Create virtual environment & install dependencies**:
   ```bash
   python -m venv .venv
   source .venv/bin/activate
   pip install -r requirements.txt
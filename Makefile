# CutFinder — development Makefile.
# Targets: setup, mac, models, check-openai, test, test-unit, test-integration, test-mac, backend, app

PYTHON  := python3
UV      := uv

.PHONY: setup mac models check-openai test test-unit test-integration test-mac backend app clean

# ── 1. setup — install everything needed to develop and run ───────
setup: \
	install-mise \
	brew-bundle \
	uv-sync

install-mise:
	@command -v mise >/dev/null 2>&1 || ( \
		echo "mise not found — install via: brew install mise"; \
		exit 1; \
	)
	mise install

brew-bundle:
	@missing=false; \
	for formula in $$(awk -F'"' '/^brew "/{print $$2}' Brewfile); do \
		if ! brew list --versions "$$formula" >/dev/null 2>&1; then \
			echo "brew-bundle: $$formula not installed — running brew bundle"; \
			missing=true; break; \
		fi; \
	done; \
	if [ "$$missing" = false ]; then \
		echo "brew-bundle: all deps already installed"; \
	fi; \
	if [ "$$missing" = true ]; then \
		brew bundle --file Brewfile; \
	fi

uv-sync:
	cd backend && $(UV) sync

# ── 2. mac — build + run the native app (Debug: runs this repo's backend/.venv) ─
# Configure your OpenAI-compatible server (e.g. OMLX, LM Studio, Ollama) in the
# app's Settings (⌘,; stored in ~/.cutfinder/config.json) or via OS env vars
# (OPENAI_BASE_URL / OPENAI_API_KEY); no .env file is read.
mac: uv-sync
	cd macos && xcodegen generate && xcodebuild -project CutFinder.xcodeproj -scheme CutFinder -configuration Debug -derivedDataPath build build -quiet
	open macos/build/Build/Products/Debug/CutFinder.app

# ── 3. models — pre-download MLX Whisper + Demucs models into <repo>/models/ ──
models: uv-sync
	cd backend && $(UV) run python ../scripts/download_whisper.py; $(UV) run python ../scripts/download_demucs.py

# ── 4. check-openai — verify the OpenAI-compatible server's endpoint & models are ready ─
check-openai: uv-sync
	cd backend && $(UV) run python ../scripts/check_openai_compat.py

# ── 5. test — full suite (incl. integration; needs ffmpeg / an OpenAI-compatible server) ─
test: uv-sync
	cd backend && $(UV) run pytest

# ── 5b. test-unit — unit tests only, fast (no external deps) ───
test-unit: uv-sync
	cd backend && $(UV) run pytest tests/unit

# ── 6. test-integration — real ffmpeg / OpenAI-compatible server (manual run) ──
test-integration: uv-sync
	cd backend && $(UV) run pytest -m integration

# ── test-mac — native UI tests (XCUITest; isolated home, real repo engine) ──
# First run on a Mac: macOS asks once to allow UI automation (admin password).
test-mac: uv-sync
	cd macos && xcodegen generate && xcodebuild test -project CutFinder.xcodeproj -scheme CutFinder -configuration Debug -derivedDataPath build -destination 'platform=macOS,arch=arm64' -quiet

# ── 7. backend — run the API engine alone with --reload (for API work / curl) ─
backend:
	cd backend && $(UV) run uvicorn cutfinder.api.app:app --reload --port 5081

# ── 8. app — package the self-setup macOS .app (+ .dmg) ─────────
app:
	./scripts/build-app.sh

# ── Cleanup (local venv, Xcode build output) ─────────────────────
clean:
	rm -rf backend/.venv macos/build

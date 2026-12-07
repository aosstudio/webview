PYTHON ?= python3
JOBS ?= 8
APK ?= out/build/apks/SystemWebView64.apk
BUILD_COMMON_PYTHON := $(abspath build-common/python)
export PYTHONPATH := $(BUILD_COMMON_PYTHON)$(if $(PYTHONPATH),:$(PYTHONPATH))
export PYTHONDONTWRITEBYTECODE := 1

.PHONY: check build verify archive

check: check-scripts
	shellcheck ci/setup-debian.sh
	$(PYTHON) scripts/verify.py

build:
	JOBS="$(JOBS)" PYTHON="$(PYTHON)" bash scripts/build.sh

verify:
	$(PYTHON) scripts/verify.py --apk "$(APK)" --sdk "$(ANDROID_HOME)"

archive:
	bash scripts/package.sh archive out/build locks/inputs.json out/aosstudio-webview-x86_64.tar.zst

check-scripts: export MYPYPATH := $(BUILD_COMMON_PYTHON)$(if $(MYPYPATH),:$(MYPYPATH))
include build-common/mk/check.mk

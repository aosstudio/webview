PYTHON ?= python3
JOBS ?= 8
ABIS ?= $(if $(APK),x86_64,x86_64 arm64-v8a)
WEBVIEW_OUT ?= out
build-dir = $(WEBVIEW_OUT)/build$(if $(filter arm64-v8a,$(1)),-$(1))
BUILD_COMMON_PYTHON := $(abspath build-common/python)
export PYTHONPATH := $(BUILD_COMMON_PYTHON)$(if $(PYTHONPATH),:$(PYTHONPATH))
export PYTHONDONTWRITEBYTECODE := 1

.PHONY: check build verify archive check-abis

check: check-scripts
	shellcheck ci/setup-debian.sh
	$(PYTHON) scripts/verify.py

build: check-abis
	$(foreach abi,$(ABIS),JOBS="$(JOBS)" PYTHON="$(PYTHON)" WEBVIEW_OUT="$(WEBVIEW_OUT)" \
		WEBVIEW_ABI="$(abi)" bash scripts/build.sh &&) true

verify: check-abis
	$(if $(and $(APK),$(word 2,$(ABIS))),$(error Set ABIS to one ABI when overriding APK))
	$(foreach abi,$(ABIS),$(PYTHON) scripts/verify.py --abi "$(abi)" --sdk "$(ANDROID_HOME)" \
		--apk "$(or $(APK),$(call build-dir,$(abi))/apks/SystemWebView64.apk)" &&) true

archive: check-abis
	$(foreach abi,$(ABIS),bash scripts/package.sh archive "$(call build-dir,$(abi))" \
		locks/inputs.json "$(WEBVIEW_OUT)/aosstudio-webview-$(abi).tar.zst" &&) true

check-abis:
	$(if $(strip $(ABIS)),,$(error Select at least one WebView ABI))
	$(if $(filter-out x86_64 arm64-v8a,$(ABIS)),$(error Unsupported WebView ABI: $(filter-out x86_64 arm64-v8a,$(ABIS))))

check-scripts: export MYPYPATH := $(BUILD_COMMON_PYTHON)$(if $(MYPYPATH),:$(MYPYPATH))
include build-common/mk/check.mk

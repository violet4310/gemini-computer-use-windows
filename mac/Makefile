.PHONY: all test
all: gsa

gsa: main.swift Gemini.swift Labels.swift Remote.swift
	swiftc -module-cache-path .build/modules main.swift Gemini.swift Labels.swift Remote.swift -o gsa

test: gsa .build/remote_tests
	.build/remote_tests
	python3 -B tests.py

.build/remote_tests: remote_tests.swift Remote.swift
	@mkdir -p .build
	swiftc -parse-as-library -module-cache-path .build/modules remote_tests.swift Remote.swift -o $@

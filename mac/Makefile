.PHONY: all test
all: gsa

gsa: main.swift Gemini.swift Labels.swift
	swiftc -module-cache-path .build/modules main.swift Gemini.swift Labels.swift -o gsa

test: gsa
	python3 -B tests.py

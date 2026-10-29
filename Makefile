.PHONY: test-pr-safe test-contract test-live-bench

test-pr-safe: test-contract

test-contract:
	python3 -m pytest tests/contract -q || python -m pytest tests/contract -q

test-live-bench:
	@echo "Brak skonfigurowanego stanowiska live-bench (zobacz tests/README.md)"

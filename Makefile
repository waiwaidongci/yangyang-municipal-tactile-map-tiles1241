.PHONY: test demo street-demo briefing-test run
test:
	python3 -m unittest
briefing-test:
	python3 -m unittest tests.test_street_briefing -v
demo:
	python3 -m service demo
street-demo:
	python3 -m service --db state/street-demo.sqlite3 demo --scenario fixtures/street-briefing.json
run:
	python3 -m service serve

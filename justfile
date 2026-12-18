test:
	uv run pytest -q

lint:
	uv run ruff check .

fix:
	uv run ruff check --fix .

run example='camera_mount':
	uv run lattice run examples/{{example}}

api:
	uv run lattice api

clean:
	rm -rf examples/*/runs

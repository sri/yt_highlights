default:
  @just -l

lint:
  uvx ruff check yt_h.py

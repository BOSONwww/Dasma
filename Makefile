.PHONY: run test native pkg

run:
	python3 -m dasma

test:
	python3 -m pytest tests/ -q

native:
	bash dasma/core/fscore/build.sh build

pkg:
	makepkg -f

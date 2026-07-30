.PHONY: check test shellcheck package build smoke clean

check: test shellcheck
	python -m py_compile sitevault.py test_sitevault.py scripts/live_smoke_test.py scripts/build_release.py

test:
	python -m unittest -v test_sitevault.py

shellcheck:
	bash -n install.sh uninstall.sh remove-old-program.sh restore-html-backups.sh \
		install-siteone-current.sh install-replayweb.sh install-browsertrix.sh install-singlefile.sh

package: check
	python scripts/build_release.py

build: check
	python -m build

smoke:
	python scripts/live_smoke_test.py https://www.python.org/about/

clean:
	rm -rf build dist __pycache__ *.egg-info

`bench.sh` uses the implementations from here, so it measures their code, not a release. It clones
a missing one from `CLOGD_OWNER` (default `clogd`), or links the checkout that `CLOGD_PHP_DIR`,
`CLOGD_RUST_DIR`, `CLOGD_JS_DIR`, `CLOGD_GO_DIR`, `CLOGD_PYTHON_DIR` or `CLOGD_JAVA_DIR` names. A
clone or a symbolic link made by hand works too.

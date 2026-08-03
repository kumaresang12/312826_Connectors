# CI/publishing tooling.
#
# These scripts are packaged separately from the runtime services so a
# release job can install *only* the helper (`pip install httpx pyyaml`
# is enough) and does not drag in the whole workspace.

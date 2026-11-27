#!/bin/bash
# Clone the frozen tenant-ledger submission repo as the build context for the
# ledger service. The ops stack builds it as-is and never modifies it.
set -e
cd "$(dirname "$0")/.."
rm -rf ledger
git clone https://github.com/sulthonzh/tenant-ledger ledger
echo "ledger fetched: $(git -C ledger rev-parse --short HEAD)"

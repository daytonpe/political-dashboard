#!/bin/sh
# Copies the site into dist/politics/ so it is served at patdayton.com/politics/
set -e
cd "$(dirname "$0")/.."
rm -rf dist
mkdir -p dist/politics/data
cp index.html dist/politics/
cp -R assets dist/politics/
cp data/*.json dist/politics/data/
echo "Built dist/politics ($(du -sh dist | cut -f1))"

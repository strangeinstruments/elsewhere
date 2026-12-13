# Maintainer: Strange Instruments <TODO: maintainer email>
pkgname=elsewhere
pkgver=0.1.0
pkgrel=1
pkgdesc="Branch and experiment with your Linux desktop configuration before applying changes — bubblewrap overlay environments for config dirs"
arch=('any')
url="https://github.com/strangeinstruments/elsewhere"
license=('MIT')
depends=('python' 'bubblewrap>=0.11')
makedepends=('python-build' 'python-installer' 'python-setuptools' 'python-wheel')
source=("$pkgname-$pkgver.tar.gz::https://github.com/strangeinstruments/elsewhere/archive/refs/tags/v$pkgver.tar.gz")
sha256sums=('SKIP')

build() {
  cd "$pkgname-$pkgver"
  python -m build --wheel --no-isolation
}

package() {
  cd "$pkgname-$pkgver"
  python -m installer --destdir="$pkgdir" dist/*.whl
  install -Dm644 LICENSE "$pkgdir/usr/share/licenses/$pkgname/LICENSE"
  install -Dm644 README.md "$pkgdir/usr/share/doc/$pkgname/README.md"
  # Optional Omarchy shell panel (copy into ~/.config/omarchy/plugins/
  # or read docs/registry-submission.md; not installed by the package).
  install -d "$pkgdir/usr/share/elsewhere/plugin"
  cp -r plugin/strangeinstruments.elsewhere "$pkgdir/usr/share/elsewhere/plugin/"
}

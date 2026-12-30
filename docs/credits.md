# Credits and license

The projects Labelburg builds on and the licenses of the parts it includes.

Labelburg, called brother_ql_web until v3.0.0, is a fork of [`pklaus/brother_ql_web`](https://github.com/pklaus/brother_ql_web). It carries the printer code of [`pklaus/brother_ql`](https://github.com/pklaus/brother_ql) and its fork [`matmair/brother_ql-inventree`](https://github.com/matmair/brother_ql-inventree), both GPLv3, in its Brother driver, with the jobs of the PT-D410, PT-D460BT, PT-D610BT, PT-E310BT and PT-E560BT after [`ptouch-print`](https://github.com/probonopd/ptouch-print) by Dominic Radermacher, GPLv3, and builds on improvements from [`tbnobody/brother_ql_web`](https://github.com/tbnobody/brother_ql_web), [`dersimn/brother_ql_web`](https://github.com/dersimn/brother_ql_web) and [`davidramiro/brother_ql_web`](https://github.com/davidramiro/brother_ql_web), for which we are grateful. Names of products and companies mentioned here are trademarks of their owners. Labelburg is not affiliated with any of them.

It is published under the terms of the GPLv3, see [LICENSE](../LICENSE). It includes software of third parties under other licenses:

- [Archivo](https://github.com/Omnibus-Type/Archivo), the typeface of the label designer, [SIL Open Font License 1.1](../app/static/designer/OFL.txt)
- [Material Design Icons](https://github.com/Templarian/MaterialDesign-Webfont) 7.4.47 by Pictogrammers, the font under the Apache 2.0 License, see [LICENSE](../app/static/mdi/LICENSE)
- [Noto Emoji](https://github.com/googlefonts/emoji-bw) by Google, the emoji on the labels, [SIL Open Font License 1.1](../app/static/emoji/OFL.txt)
- The fasteners drawn as in [gflabel](https://github.com/ndevenish/gflabel) by Nicholas Devenish under the BSD 3-Clause License, and the [electronic symbols](https://github.com/chris-pikul/electronic-symbols) by Chris Pikul under the MIT License, built into one font by `tools/symbols_font.py`, see [LICENSE](../app/static/symbols/LICENSE)
- [zxing-wasm](https://github.com/Sec-ant/zxing-wasm) 3.1.6 by Ze-Zheng Wu, which reads codes with the camera, under the MIT License, see [LICENSE](../app/static/designer/vendor/zxing-wasm/LICENSE), built from [zxing-cpp](https://github.com/zxing-cpp/zxing-cpp) under the Apache 2.0 License, see [LICENSE](../app/static/designer/vendor/zxing-wasm/LICENSE-zxing-cpp)
- The pictograms and the photo silhouette of the demo labels from [Wikimedia Commons](../app/labeldesigner/demos/images/SOURCES.md), public domain and CC0
- The names of months and weekdays from the [Unicode CLDR](https://cldr.unicode.org/), written by `tools/date_names.py` with [Babel](https://babel.pocoo.org/), under the Unicode License V3, see [LICENSE](../app/labeldesigner/cldr/LICENSE)
- The sheets of labels for office printers, checked against the label templates of [gLabels](https://github.com/jimevins/glabels-qt) by Jaye Evins under the MIT License, see [catalog.py](../app/labeldesigner/drivers/ipp/catalog.py)
- The protocol of Supvan's label printers, ported from [supvan-cups](https://github.com/heeen/supvan-cups) by Florian Haenel and the [Katasymbol web print studio](https://github.com/khromov/supvan-katasymbol-printer-web-ui) by the Katasymbol Web contributors, both under the MIT License, see [LICENSE](../app/labeldesigner/drivers/supvan/LICENSE)

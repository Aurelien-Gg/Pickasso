# References and third-party software

Pickasso's UI is an independent implementation. The supplied Amira electron-microscopy brochure and FIB-SEM datasheet informed the workflow: linked views, labeling, surface inspection, measurements, and exports. No Amira code, branding, or licensed assets are included.

The existing local segmentation prototype informed the ETSAM adapter's two-stage inference, block handoffs, percentile normalization and start-frame treatment. Pickasso keeps its own workspace, application dependencies, worker requests, and result files. It does not modify the prototype or its model installation.

- **Three.js 0.180.0** is bundled for offline 3D rendering under its [MIT license](../pickasso/static/vendor/THREE-LICENSE.txt). The bundled files are `three.module.js`, `three.core.js`, and `OrbitControls.js`. [Upstream documentation](https://threejs.org/docs/).
- **NumPy, SciPy, scikit-image, Pillow, mrcfile, tifffile** are installed through Python packaging. Their licenses remain with the installed distributions. [mrcfile geometry and I/O documentation](https://mrcfile.readthedocs.io/en/stable/usage_guide.html), [scikit-image segmentation documentation](https://scikit-image.org/docs/stable/api/skimage.segmentation.html).
- **ETSAM and model checkpoints** are not bundled or downloaded by Pickasso. The worker uses an existing checkout at revision `58e8df83c70f4ead81045891a1b34eed2a87a9b4`, verifies the two checkpoint checksums, and uses that installation's dependencies. Consult the checkout's license and model terms before distributing it.

No external font, analytics, CDN, or API is required during normal application use.

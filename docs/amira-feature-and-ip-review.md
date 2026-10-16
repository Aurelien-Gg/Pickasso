# Amira feature and IP review for Pickasso

Research date: 6 October 2026. Scope: the local Pickasso prototype, public Amira documentation and licensing, Swiss software law, and a preliminary patent search. This is a technical research assessment, not a legal opinion or a freedom-to-operate clearance.

## Decision

**You can build an independent segmentation workbench with a very extensive overlap in capabilities with Amira.** Linked views, materials, brushes, thresholding, watershed, interpolation, surfaces, measurements, registration and model training are useful requirements for a competing product. Their presence in Amira, including a paid extension, does not by itself give Thermo Fisher exclusive rights to those functions.

The defensible route is to implement those requirements from public methods, appropriately licensed libraries and your own design. Swiss copyright protects expression, including software code, rather than the underlying ideas or algorithms. Protection is automatic; there is no Swiss copyright register that can provide a complete list of protected parts of Amira. [Swiss Federal Institute of Intellectual Property: copyright basics](https://www.ige.ch/en/protecting-your-ip/copyright/the-basics).

**An LLM rewrite does not establish that route.** A translation or restructuring may still reproduce protected expression even when no line is identical. Conversely, reproducing only an unprotected function does not automatically infringe copyright. The output, its sources, the means of obtaining those sources, contractual restrictions and any relevant patents need separate analysis. Swiss law expressly protects qualifying derivative works and reserves rights over alterations and derivatives. [Copyright Act, Articles 2–3 and 10–11](https://www.suisa.ch/dam/jcr%3A7cb544f8-aa3b-472f-98d3-bfb9fb805ca8/Urheberrecht-CopA-EN.pdf).

This review therefore recommends features and implementation sources. It does **not** certify that the current code has an independent origin: the development history and any material supplied to LLMs remain unverified.

## What the prototype actually contains

The inspected project is a Python application with a local browser interface. Its core operations call NumPy, SciPy and scikit-image; Three.js is bundled for rendering. Static source inspection supports the following findings:

| Existing area | Evidence in Pickasso | Assessment |
| --- | --- | --- |
| Temporary selections, label assignment, material locks and visibility | [selection.py](../pickasso/selection.py), [materials.js](../pickasso/static/materials.js) | General editing concepts with an implementation that can be reviewed independently of Amira. |
| Brush, erase, polygon/freehand/rectangle, threshold, region and component selection | [processing.py](../pickasso/processing.py), [selection.py](../pickasso/selection.py) | Region propagation uses SciPy. Sharing these tool categories with Amira is not itself evidence of copying code. |
| Morphology and interpolation | Same files; `_signed_distance` in `processing.py`, `refine` in `selection.py` | Uses SciPy morphology and distance transforms; interpolation blends endpoint signed distances. Preserve the actual source history of the surrounding code. |
| Surfaces and linked slice/volume views | `mesh` in [processing.py](../pickasso/processing.py), [viewer3d.js](../pickasso/static/viewer3d.js), [visualization.py](../pickasso/visualization.py) | Surface extraction calls `skimage.measure.marching_cubes`; browser rendering uses Three.js and shader code. The shader's authorship still needs the same provenance evidence as other custom code. |
| Object measurements, picks and exports | [components.py](../pickasso/components.py), [processing.py](../pickasso/processing.py), [workspace.py](../pickasso/workspace.py) | Public-library connectivity and project-specific data handling are visible in the source. |
| Source import and saved projects | `_read_image` in [workspace.py](../pickasso/workspace.py) | MRC-family, TIFF/OME-TIFF and NPY imports; grayscale 2D/3D data. No AmiraMesh reader was identified. |
| Optional ETSAM inference | [etsam_worker.py](../pickasso/etsam_worker.py), [jobs.py](../pickasso/jobs.py) | Uses an external pinned checkout and two checksum-verified weights. It does not bundle or download them. |

The [workbench requirements](amira-workbench.md) explicitly identify Amira screenshots and public manuals as design inputs. The [third-party document](third-party.md) asserts that no Amira code or assets are included. That assertion is **not independent proof**: this folder has no `.git` directory, and static inspection cannot establish what earlier developers or LLM sessions saw. The inspected [segmentation screenshot](screenshots/segment.png) has Pickasso branding and a dark blue interface; appearance alone cannot settle copyright or design-right questions.

No application behavior was changed for this review. The [inspection inventory](evidence/amira-ip-review-inventory.json) records hashes of the source and documentation snapshot. Existing test reports were treated as historical project records; the application test suite was not rerun for this documentation-only review.

## Feature decisions

Amira's current public [segmentation workroom description](https://www.thermofisher.com/us/en/home/electron-microscopy/products/software-em-3d-vis/3d-visualization-analysis-software/segmentation-workroom.html) describes manual and assisted selection, refinement, learning workflows and model management. Its [extension catalog](https://www.thermofisher.com/us/en/home/industrial/electron-microscopy/electron-microscopy-instruments-workflow-solutions/3d-visualization-analysis-software/amira-software-extensions.html) and [cell-biology brochure](https://documents.thermofisher.com/TFS-Assets/MSD/brochures/amira-software-cell-biology-tn006-en.pdf) broaden the comparison to advanced image analysis, filament work, additional formats, large volumes and meshing. These describe capabilities; they are not grants to reuse Amira's implementation. Older extension names should not be treated as a verified current sales configuration.

**“Candidate” below means an independent implementation is a reasonable development direction. It does not mean every possible implementation is patent-free or that the existing implementation's provenance has been cleared.** Proposed library integrations still need version-specific license and engineering checks.

| Capability | Pickasso now | Independent implementation direction | Specific boundary |
| --- | --- | --- | --- |
| Orthogonal slices, 3D locator, crosshairs, docked controls | Present | Keep and improve the existing navigation model. | Design your own visual composition, icons and help text; functional similarity does not license artwork. |
| Labels/materials, locks, add/subtract/replace, snapshots | Present | Keep the selection/label separation and extend it for your users. | Do not copy protected code, implementation structure or documentation without rights. Generic labels and functional data models are not automatically exclusive. |
| Brushes, lasso, rectangle, intensity thresholds, region grow | Present | Improve responsiveness and scientific controls. | No need to obtain Amira internals for these operations. |
| Automatic thresholds: Otsu, multi-Otsu, local thresholds | Not identified | **Candidate:** scikit-image filters. [API](https://scikit-image.org/docs/stable/api/skimage.filters.html) | Specify your own preprocessing and handling of unusual data; do not claim identical Amira results without validation. |
| Seeded watershed and object splitting | Not identified | **Candidate:** `skimage.segmentation.watershed` with user markers. [API](https://scikit-image.org/docs/stable/api/skimage.segmentation.html) | The watershed concept is not exclusive to Amira. A particular later refinement could raise separate patent questions. |
| Random-walker and active-contour tools | Not identified | **Candidate:** public scikit-image implementations. [API](https://scikit-image.org/docs/stable/api/skimage.segmentation.html) | Verify dimensional support; the available algorithms are not interchangeable 2D/3D replacements. |
| Fill holes, remove islands, smooth, dilate/erode | Present | Extend existing SciPy operations; add public top-hat/reconstruction methods where useful. [Morphology API](https://scikit-image.org/docs/stable/api/skimage.morphology.html) | Reproduce the mathematical operation using a legitimate source. |
| Slice interpolation | Present | Improve the existing distance-based interpolation with documented public methods. | Similar output is not by itself copying; decompiled implementation details are a different issue. |
| Trainable texture/pixel classification | Not identified | **Candidate:** multiscale image features plus a random forest; a public scikit-image example demonstrates this workflow. [Example](https://scikit-image.org/docs/stable/auto_examples/segmentation/plot_trainable_segmentation.html) | Check scikit-learn and example licenses if adopted. Train with data you may use. |
| Prompted AI segmentation and model training | ETSAM inference only | **Candidate:** independently integrate licensed models, training code and weights. [SAM 2 source and license information](https://github.com/facebookresearch/sam2) | Model weights, training data and inherited code have separate terms. Do not extract an Amira model. See the patent and ETSAM sections. |
| Model manager, job queue, validation scores | Jobs/results partially present | **Candidate:** your own job orchestration, model metadata and evaluation workflow. | Build your own interface and schemas; do not copy proprietary presets or model packages. |
| Registration and slice alignment | Not identified | **Candidate:** evaluate SimpleITK's public registration framework. [About SimpleITK](https://simpleitk.org/about.html) | Calibration, transforms and validation are engineering work; specialized acquisition-linked methods need additional patent screening. |
| Filaments, skeleton graphs, lengths and branch statistics | Not identified | **Candidate:** public ridge filtering, skeletonization and your own graph analysis. [Filters](https://scikit-image.org/docs/stable/api/skimage.filters.html), [morphology](https://scikit-image.org/docs/stable/api/skimage.morphology.html) | This is not automatic reproduction of an Amira tracing algorithm or its performance. Review a specific advanced method before adopting it. |
| Surface rendering, clipping, volume rendering, MIP | Present as sampled previews | Improve the existing rendering and public-library surface extraction. | A copied renderer/shader remains a source issue; a specialized codec is a separate patent question. |
| Richer measurements, tables, charts and batch export | Basic measurements/picks present | **Candidate:** calibrated measurements, shape descriptors and reproducible export. | Specialized AI edge-refinement metrology warrants a claim-level patent review below. |
| Very large volumes and multiresolution browsing | Memory maps and caches present; no full pyramid engine identified | **Candidate:** design chunked storage, pyramids and asynchronous loading from documented methods. | Do not extract proprietary large-data readers/codecs. The VSG compression patent lead is narrower than “large volume viewing.” |
| Multichannel, time series and tracking | Outside the current grayscale 3D model | **Candidate:** design explicit channel/time axes and use public tracking methods. | More than a UI switch: labels, geometry, cache keys and exports need a coherent extension. |
| More microscopy file formats | Limited current formats | **Candidate:** independently licensed readers. Bio-Formats is an option, with mixed component licenses. [OME licensing](https://www.openmicroscopy.org/licensing/) | Some readers are GPL; permissive use of other components does not license the entire reader collection. |
| AmiraMesh `.am` import/export | Absent | **Candidate:** begin with the publicly documented uniform-grid scalar subset. [KTH format notes and public-domain sample](https://www.csc.kth.se/~weinkauf/notes/amiramesh.html) | Do not advertise full Amira project compatibility. Compression, label metadata, graph objects and scripts need their own specifications and tests. |
| Scripting, reusable workflows and plugins | No general user workflow system identified | **Candidate:** define your own API and file schema around Pickasso operations. | API compatibility may require further analysis; an SDK license is not permission to embed Amira in a competitor. |
| Tetrahedral/finite-element meshing | Absent | **Candidate at the capability level:** select and review a suitable independently licensed mesher first. | No meshing library or specialized meshing patent was cleared in this review. Surface extraction is not a finite-element meshing suite. |

A practical next sequence for this prototype is **automatic thresholds → seeded watershed/splitting → texture classification → registration → filament analysis**. These fill visible gaps and have public implementation starting points. Model training, large-volume pyramids and time series are also legitimate product directions, but require more infrastructure and dependency review.

For AmiraMesh, the KTH page documents a limited binary uniform-grid representation and explicitly dedicates its sample reader to the public domain. Use a robust implementation with independently generated fixtures and data you may use. This provides a concrete compatibility path without obtaining Amira's program code; it does not establish support for every `.am`, SpatialGraph or `.hx` project variant.

## Material that requires additional rights or a specific legal basis

| Proposed reuse | Assessment |
| --- | --- |
| Amira executables, DLLs, installation files or runtimes inside Pickasso/GitHub releases | Do not redistribute without an applicable grant. A seat on a university machine does not establish redistribution rights. |
| Proprietary source/decompiled code, including LLM-translated versions | Do not treat changed text as permission. Review both the resulting expression and the original access/decompilation. An applicable exception or permission would need to cover the actual activity. |
| Amira SDK code or libraries used to build a competing application | Requires review of the specific development agreement; the published restriction is described below. |
| Extracted icons, logos, shaders, interface artwork, help text, tutorial images or sample datasets | Do not assume public visibility or inclusion in an installation permits republication. Obtain permission or use assets with their own suitable license. |
| Amira model weights or proprietary training packages | Do not extract and redistribute them merely because inference is available through the UI. Find an applicable model license or use independently licensed alternatives. |
| Pixel-for-pixel visual cloning and confusing product branding | Use your own design and identity. Functional controls can be shared while particular artwork/compositions may have protection. No design or trademark register clearance was conducted. [WIPO: designs and graphical interfaces](https://www.wipo.int/en/web/designs/index) |
| An open-source component also used by Amira | Obtain it from its upstream project under that component's license. Thermo Fisher's use of a library does not make all upstream code proprietary. |

Changing names, changing a percentage of code, using a different language, charging nothing or having an LLM produce the final text is not a substitute for this analysis. A useful specification says what Pickasso should do in terms of user inputs, outputs and mathematical behavior. It should not carry copied protected implementation detail into a supposedly independent build.

## University use, EULA and observation

The available [July 2025 FEI SAS global EULA](https://documents.thermofisher.com/TFS-Assets/MSD/Licensing-Information/FEI-SAS_ThermoFisher_EULA_VDS%20software%20GLOBAL_july2025.pdf) is a reference, not proof of the university's accepted agreement:

- §2(a) limits academic use to specified institutional educational/research purposes; installation at a university does not establish the license category.
- §§5(a), 5(b), 5(f) restrict redistribution, reverse engineering and derivatives; §9 addresses confidentiality.
- §5(g) expressly restricts using the SDK to create competing software.
- §2(f)'s limited academic runtime distribution requires a separate Developer Academic agreement. It is not a general free-GitHub permission.
- §3 recognizes third-party licenses. §15 selects French law and Bordeaux courts for licensees outside the US, Canada and Mexico.

Those contract terms do not establish ownership of every segmentation feature. Their applicability and enforceability require the actual agreement and relevant mandatory law.

Under Swiss **Copyright Act Article 21** and **Copyright Ordinance Article 17**, there is a limited route to necessary interface information for interoperability. The ordinance distinguishes observation/study/testing during intended use from decoding; the latter has conditions including essential information not otherwise readily available and restrictions on using it to create a program with substantially similar expression. This is not a general authorization to decompile a program to reproduce its implementation. [Act](https://www.suisa.ch/dam/jcr%3A7cb544f8-aa3b-472f-98d3-bfb9fb805ca8/Urheberrecht-CopA-EN.pdf), [Ordinance](https://www.suisa.ch/dam/jcr%3A0000fe0f-d82c-47db-908e-13e10b9ea519/Urheberrechtsverordnung-CopO-EN.pdf).

French law also provides observation and limited interoperability exceptions, and invalidates contractual clauses contrary to specified exceptions. That matters to the reference EULA's choice of law, but does not establish that every dispute involving a Swiss developer is governed only by French law. [French Intellectual Property Code, L122-6-1](https://www.legifrance.gouv.fr/codes/article_lc/LEGIARTI000044365559).

A two-team clean-room process can help demonstrate independent implementation from lawfully obtained functional requirements. It does not retroactively authorize an unlawful first step or remove patent and confidentiality issues. An LLM replacing the second team does not change that principle. [WIPO study on IP and mobile applications, software reverse engineering discussion](https://dacatalogue.wipo.int/projectfiles/DA_4_11_23_24_27_01/IP_and_Mobile_Apps/EN/ip_and_mobile_applications_study.pdf).

Free publication is still distribution. Swiss private-use and scientific-research copying provisions do not supply a blanket software-cloning exception. Also check who can license Pickasso: Article 17 gives an employer exclusive software-use rights in specified employment circumstances; a student's or researcher's position depends on their role and agreements. Merely using university equipment does not settle ownership. [Copyright Act, Articles 17, 19 and 24d](https://www.suisa.ch/dam/jcr%3A7cb544f8-aa3b-472f-98d3-bfb9fb805ca8/Urheberrecht-CopA-EN.pdf).

## Patent leads: specific methods, not a segmentation monopoly

I searched public records using Amira and relevant company names, including Thermo Fisher, FEI and Visualization Sciences Group, and inspected the claims of the following publications. A patent mentioning Amira as an analysis tool is not necessarily a patent owned by Amira's supplier or one that covers Amira itself.

| Publication | What the inspected claims concern | Relevance to Pickasso |
| --- | --- | --- |
| [US12293525B2 — Artificial intelligence enabled metrology](https://patents.google.com/patent/US12293525B2/en), FEI | Claim 1 combines segmentation into classes including boundaries, a virtual area around boundary pixels, edge finding and metrology, with two CNNs distinguishing key-point and remaining classes. Other independent claims must also be considered. | A targeted review is appropriate before implementing that combination. Generic training, two-stage inference or measuring an ordinary mask alone does not establish that these limitations are met. I did not identify this complete chain in Pickasso. The method claim should not be dismissed merely because Pickasso is standalone software. |
| [EP4024037B1 — Parallel image segmentation and spectral acquisition](https://patents.google.com/patent/EP4024037B1/en), FEI | The inspected independent claims concern scanning microscopy, image/spectral detection, segmentation and acquisition control, including dwell-time relationships. | Current offline volume editing lacks the described acquisition system. Reassess if Pickasso starts controlling microscope scanning or spectral acquisition. |
| [US8019151B2 — GPU image compression/decompression](https://patents.google.com/patent/US8019151B2/en), associated with Visualization Sciences Group | Claim 1 describes GPU frequency transformation and regrouping coefficients of like order from multiple image sub-blocks before CPU storage/transmission; other claims cover corresponding decompression/system arrangements. | This is a specialized codec lead. Ordinary RAM caching, rendering or loading chunks is not by itself that claimed combination. Check it if implementing a corresponding GPU compression/remote-viewing pipeline. |

These are **leads, not infringement findings or an exhaustive patent list**. Claim interpretation, every relevant independent claim, equivalents, related applications, validity, expiry, current ownership and territorial coverage need expert examination for a concrete implementation. A US grant does not itself establish a Swiss right; an EP publication does not establish current enforceability in Switzerland. Official register status and Swiss validation were not verified here. The attempted EPO register retrieval was unsuccessful.

Independent code and an open-source license do not provide blanket protection against someone else's patents. A proper freedom-to-operate search is tied to the actual technical solution, relevant countries and current patent families, including owners other than Thermo Fisher. [Swiss IPI: freedom-to-operate searches](https://www.ige.ch/en/ip-search/searches/freedom-to-operate-search).

## Dependency and publication findings

**Pickasso needs its own licensing decision.** No root `LICENSE` or project license declaration was present in the inspected [pyproject.toml](../pyproject.toml). Publishing a repository for free is not the same as granting an open-source license. Decide who holds the rights before choosing one; no license has been added by this review.

**Preserve dependency notices in the distribution you actually ship.** [Three.js's MIT notice](../pickasso/static/vendor/THREE-LICENSE.txt) is already bundled. The installed Python distribution metadata identifies BSD-family terms for the main scientific stack and MIT-CMU for Pillow, with additional bundled-component licenses in some packages. scikit-image itself documents multiple per-file licenses. A frozen executable/installer needs a notice inventory covering what it bundles; a source package installing dependencies is a different distribution. [scikit-image license](https://scikit-image.org/docs/stable/license.html). This was not a complete binary-distribution license audit.

**ETSAM has several relevant layers:**

- The pinned checkout `58e8df83c70f4ead81045891a1b34eed2a87a9b4` declares MIT in its root [LICENSE](https://github.com/jianlin-cheng/ETSAM/blob/58e8df83c70f4ead81045891a1b34eed2a87a9b4/LICENSE).
- The two weight hashes in Pickasso match the files listed by the [Zenodo model record](https://zenodo.org/records/17571925). The depositor's [DataCite DOI metadata](https://api.datacite.org/dois/10.5281/zenodo.17571925) identifies **CC BY 4.0** for that model record. That metadata was retrieved successfully via HTTP even though the browsing tool could not render the API endpoint. The weight files were not downloaded for this review.
- The checkout contains Meta copyright headers in `sam2/build_sam.py` and `sam2/sam2_video_predictor.py`. Upstream [SAM 2](https://github.com/facebookresearch/sam2#license) uses Apache 2.0 for its model checkpoints, training and demo code, with separately identified third-party material. Only a root MIT license was located by the focused LICENSE/NOTICE filename search in the inspected ETSAM checkout. Clarify preservation of inherited license terms and notices before bundling; this observation is not a legal conclusion that the entire ETSAM distribution is infringing.

For any future model bundle, preserve required attribution, license links/text and modification notices under the applicable terms; CC BY also requires attribution and identification of changes. Its grant has limits, including that it does not license patent or trademark rights. [CC BY 4.0 legal code](https://creativecommons.org/licenses/by/4.0/legalcode). Keeping an installation external does not establish that every possible use of it is authorized.

## Concrete next steps

1. **Continue feature development from the candidate table.** Record the public algorithm, library/version/license and your own requirements for each new feature. Use synthetic or otherwise authorized test data.
2. **Resolve the existing code's origin.** Establish whether Amira source, decompiled material, SDK code, extracted assets or proprietary models entered any prototype or LLM session. Preserve the actual history; a new assertion of independence cannot substitute for it. If such material was used, obtain advice on the affected components and a lawful remediation path before release.
3. **Get the installation's actual agreement from the facility/university.** Confirm the license type, accepted EULA/version, amendments and intended access/use. This research did not access the licensed Amira installation or its purchase records.
4. **Settle publication ownership and notices.** Confirm university/employer rights, choose the project license, review all bundled assets and dependencies, and resolve ETSAM inheritance if bundling it. Verify the existing independence claim in `docs/third-party.md` before relying on it publicly.
5. **Commission focused review where it matters.** A Swiss IP/software lawyer or university legal/technology-transfer office can resolve the actual contract and provenance issues. A patent professional can screen a defined advanced method and target jurisdictions; the three leads above make that discussion concrete.

The available evidence supports a substantial independent Pickasso feature roadmap. It does not support embedding Amira, assuming an LLM removes legal dependencies, or declaring the current project legally cleared without the missing provenance and contractual facts.

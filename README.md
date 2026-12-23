# MASTER CONTEXT HANDOFF
## Circular Void Detection Using Classical Image Processing

### 1. Project Overview

We are working with a grayscale image-processing algorithm designed to detect circular voids in images.

A void is practically a slightly dark circular spot in the grayscale image. These spots are not necessarily clearly visible to the human eye, which makes their detection challenging.

The objective is to identify these circular voids using classical image-processing techniques, without relying on deep learning or neural networks.

The existing algorithm uses a combination of:
- Image cropping and geometric transformations.
- CLAHE for contrast enhancement.
- Canny edge detection.
- Dilation and mask generation.
- Inpainting and padding.
- Pixel intensity inversion.
- Integral image computation.
- Average box filtering.
- Multiple smoothed images.
- Blob detection.
- Image normalization.
- Laplacian of Gaussian (LoG).
- Final void detection.

The algorithm has already undergone multiple experiments to improve detection and eliminate false positives.

---

# 2. Complete Algorithmic Flow

The algorithm has two interconnected branches after the initial geometric preprocessing.

## Branch A: Mask Generation

The initial pipeline is:

1. Input image.
2. ROI selection and cropping.
3. Rotation + Flip.
4. Inversion.
5. CLAHE.
6. Canny edge detection.
7. Dilation.
8. Mask generation.

The output of this branch is the mask used in the subsequent processing pipeline.

## Branch B: Image Enhancement and Void Detection

Two outputs feed into this branch:

- Output of Rotation + Flip.
- Output of Mask Generation.

The complete sequence is:

1. Inpainting.
2. Padding.
3. Pixel intensity inversion.
4. CLAHE.
5. Integral image computation.
6. Average box filtering.
7. Generation of smooth images.
8. Application of multiple filters.
9. Generation of N blob images.
10. Generation of the final blob image.
11. Normalization of the final blob image.
12. Laplacian of Gaussian (LoG).
13. Void detection.

### Important clarification about the integral-image section

The exact implementation details of this section have not yet been established.

The handwritten diagram shows the following conceptual structure:

- Integral image.
- Multiple box filters.
- Multiple smooth images.
- Multiple blob images (img1, img2, img3, etc.).
- Final blob image.
- Normalized blob image.
- LoG.
- Void detection.

It is currently understood that the integral image is used in the box-filtering process.

However, the following details remain unknown:

- Whether multiple box filters of different window sizes operate on the same integral image.
- How the average box filters are positioned.
- How the smoothed images are converted into blob images.
- How the N blob images are combined into the final blob image.
- What exact normalization operation is performed.

These should be investigated using the implementation rather than assumed.

---

# 3. Initial Algorithm Experiments

The second handwritten page documents different algorithm formulations and their observed outcomes.

The corrected experimental history is as follows.

| No. | Algorithm formulation | Observation |
|---|---|---|
| 1 | CLAHE | Improved visibility |
| 2 | CLAHE + Hough Circles | Could not detect circles |
| 3 | CLAHE + Thresholding + Circularity | Could not detect circles |
| 4 | CLAHE + LoG | Could not detect circles |
| 5 | CLAHE + Blob detection filters + Hough Circles | Could not detect bright indicators for the defect |
| 6 | CLAHE + Blob detection filters + Circularity | Detected bright indicators along with non-circular false positives. Tested on a single image. |
| 7 | CLAHE + Blob detection + LoG | Detected bright indicators along with circular false positives. Tested on a single image. |
| 8 | CLAHE + Gaussian difference + Blob detection + LoG | Indicators were lost because of loss of information. |
| 9 | CLAHE + Morphological filter + Blob detection + LoG | Indicators were lost because of loss of information. |
| 10 | CLAHE + Blob detection (adjusted box-filter sizes) + LoG | Two voids were detected along with false positives. |

### Interpretation of the experimentation

The experiments indicate that:

- CLAHE improved image visibility.
- Hough Circle detection and basic thresholding/circularity approaches were unsuccessful.
- Blob detection became a more promising direction.
- Combining blob detection with LoG produced detectable candidates.
- Some preprocessing approaches caused useful indicators to disappear because of information loss.
- Adjusting box-filter sizes improved detection, although false positives remained.

The experimental progression eventually led to the more elaborate pipeline involving padding, Canny edge detection, blob detection and LoG.

---

# 4. Further Experiments: False Positive Removal

The third handwritten page documents three additional experiments.

### Experiment 1

**Algorithm:**

Padding + Canny edge detection (end-marker removal) + CLAHE + Blob detection (adjusted box-filter sizes) + LoG.

**Observation:**

Removed false positives because end markers were close to the image edges.

### Experiment 2

**Algorithm:**

Padding + Canny edge detection on CLAHE image (end-marker removal + text removal) + CLAHE + Blob detection (adjusted box-filter sizes) + LoG.

**Observation:**

Removed false positives caused by letters/text.

### Experiment 3

**Algorithm:**

Padding + Canny edge detection on CLAHE image (end-marker removal + text removal) + CLAHE + Blob detection (adjusted box-filter sizes) with alpha parameters + LoG.

**Observation:**

Removed the remaining false positives.

### Significance

These experiments show that false-positive removal was approached through preprocessing and image-region handling rather than simply changing the final circle-detection criteria.

The algorithm was progressively modified to remove:
1. False positives associated with end markers near image boundaries.
2. False positives associated with letters.
3. Remaining false positives using alpha parameters in blob detection.

---

# 5. Current Major Problem: Systematic Bottom-Right Displacement

This is the primary problem currently under investigation.

### Observed behaviour

The algorithm detects circular voids, but the detected circles are consistently positioned slightly towards the bottom-right of the actual voids.

This is not an isolated occurrence.

The displacement appears across practically every detection.

The actual voids are slightly dark circular spots, and the detected circle centres do not appear to align perfectly with the physical centres of these spots.

The concern is that some stage of the image-processing pipeline is introducing a systematic spatial bias.

### Initial hypothesis proposed by the user

The user suspects that the integral-image section could be responsible.

The reasoning is:

1. An integral image is conceptually similar to a 2D prefix-sum or dynamic-programming table.
2. Its accumulation convention starts from the top-left.
3. The algorithm subsequently uses box filters to calculate rectangular/box-region averages.
4. There might be an issue with how these rectangular regions are calculated or spatially associated with pixels.
5. This could potentially cause the resulting blob responses to be shifted towards the bottom-right.

The user proposed investigating whether computing the integral image from the bottom-right instead could eliminate the displacement.

### Assessment of this hypothesis

The integral image is a legitimate area to investigate, but its top-left accumulation convention alone does not cause a spatial shift.

For an image I, the standard integral image is:

S(x,y) = sum of all I(i,j) for i ≤ x and j ≤ y.

Rectangular sums are recovered using four integral-image values:

Sum = S(x2,y2) - S(x1,y2) - S(x2,y1) + S(x1,y1).

When implemented correctly, this calculates the requested rectangular region independently of the direction in which the cumulative table is constructed.

Therefore, reversing the accumulation direction is not currently justified.

A more plausible issue within this section would be:

- Incorrect rectangle boundary indexing.
- Off-by-one errors.
- Asymmetric box-filter windows.
- Incorrect window anchoring.
- Incorrect association of a filtered response with its corresponding image coordinate.
- Incorrect handling of even-sized filter windows.

For example, if a box filter computes an average over a window beginning at (x,y), but associates that average with the top-left coordinate rather than the window centre, it can introduce a systematic spatial offset.

This is a hypothesis requiring implementation-level verification, not an established explanation.

---

# 6. Other Potential Sources of Spatial Displacement

The investigation must consider the entire pipeline, not just integral images.

The following are possible sources.

### A. Rotation + Flip

The algorithm performs rotation and flipping before subsequent processing.

Potential issue:

- Incorrect transformation-coordinate mapping.
- Incorrect rotation-centre convention.
- Incorrect inverse transformation when mapping detected coordinates back to the original image.

### B. Padding

The algorithm pads the image before the integral-image and filtering operations.

Potential issue:

- Padding offsets not being removed correctly.
- Incorrect coordinate translation when returning to the original image.
- Asymmetric padding or incorrect bookkeeping of padding dimensions.

### C. Integral Image and Box Filtering

This is an important investigation area.

Potential issue:

- Incorrect integral-image indexing.
- Incorrect box boundaries.
- Asymmetric filter positioning.
- Window-centre versus window-origin mismatch.

### D. Smooth Image Generation

Multiple smooth images are generated after box filtering.

Potential issue:

- Incorrect spatial alignment of filtered responses.
- Different filter sizes producing differently aligned outputs.
- Incorrect cropping when generating smooth images.

### E. Multiple Blob Images and Final Blob Image

The algorithm generates N blob images and combines them into a final blob image.

Potential issue:

- Different blob images may have spatial misalignment.
- Incorrect combination or accumulation of blob responses.
- Incorrect handling of borders between differently filtered images.

### F. Normalization

Normalization is unlikely to independently produce a coordinate translation, but the implementation should be checked for any cropping or indexing associated with it.

### G. LoG

LoG is based on Gaussian smoothing and the Laplacian operator.

A correctly implemented symmetric LoG operation should not inherently favour the bottom-right.

However, kernel anchoring, boundary handling and response-coordinate mapping could introduce implementation-dependent errors.

### H. Final Void Detection

The final detection stage could also be responsible.

Potential issue:

- Incorrect centre calculation.
- Incorrect bounding-box centre.
- Incorrect centroid calculation.
- Incorrect conversion between image coordinate systems.

The detected circle centre may not necessarily represent the actual physical centre of the dark void.

---

# 7. Proposed Debugging Strategy

The suggested approach is to identify the first stage where the displacement appears.

Do not immediately modify the integral-image direction.

Use one image containing a clearly identifiable void and track its centre through the pipeline.

Record the coordinates at:

1. After Rotation + Flip.
2. After Inpainting and Padding.
3. After Integral Image computation, with appropriate coordinate interpretation.
4. After each box-filter operation.
5. After generation of individual smooth images.
6. After generation of individual blob images.
7. After final blob-image combination.
8. After normalization.
9. After LoG.
10. After final void detection.

Compare each detected or response location against the expected void centre, taking coordinate transformations and padding offsets into account.

The first stage where a consistent displacement appears will substantially narrow the investigation.

---

# 8. Questions Already Identified but Not Yet Resolved

The following implementation questions remain open:

1. What are the exact dimensions of the average box filters?
2. Are multiple box filters applied independently to the same integral image?
3. Are the filter windows centred on each pixel?
4. Are the filter dimensions odd or even?
5. How are the different smooth images converted into N blob images?
6. How are the N blob images combined into the final blob image?
7. What normalization operation is applied?
8. How is LoG applied to the normalized blob image?
9. How is the final void centre calculated?
10. At which processing stage does the bottom-right displacement first appear?

These questions should be answered by examining the actual implementation and intermediate images.

---

# 9. Working Principles for the Investigation

The user wants a technically rigorous investigation.

Important instructions for continuing the work:

- Do not automatically agree with the user's hypotheses.
- Do not assume the integral image is responsible just because its accumulation begins at the top-left.
- Examine the entire algorithm before concluding.
- Preserve the existing algorithm and its experimental history.
- Distinguish confirmed facts from possible explanations.
- Do not introduce unnecessary alternative algorithms or replace the classical image-processing approach.
- Prioritise identifying the actual source of the systematic displacement.
- Pay particular attention to the integral-image, average-box-filtering, smooth-image and blob-image-generation stages.
- Use intermediate-stage diagnostics to establish where the displacement originates.
- Do not modify the algorithm based on an unverified assumption.

## Current Status

The complete high-level algorithmic flow and experimental history have been established from the handwritten notes and the user's clarifications.

The main unresolved technical issue is the systematic bottom-right displacement of detected circular voids.

The integral-image and box-filtering section is a major area of interest, but no root cause has been established.

The next step is to investigate the implementation, particularly the coordinate handling and spatial alignment throughout the integral-image → box-filtering → smooth-image → blob-image pipeline.


# ByteTrack sampled association adapter

The Kalman filter, track state and two-stage high/low-score association are derived
from FoundationVision/ByteTrack, commit
`d1bf0191adff59bc8fcfeaa0b33d3d1642552a99`, under the adjacent MIT LICENSE.
Copyright (c) 2021 Yifu Zhang.

Local adaptations:

- Relative package imports and NumPy-compatible `float` dtype.
- Continuous normalized-box IoU and SciPy partial assignment replace optional
  `cython_bbox`/`lap` dependencies. Dummy assignments preserve a cost cutoff.
- Track objects retain the latest observed bounding box. Kalman predictions are
  used for association; the public report exports observations.
- The calling adapter bounds frames and regions, resets across sparse gaps or
  detector-region changes, and remaps internal IDs to anonymous IDs per report.

Upstream source identity is the commit specified above.
The adapted files have different checksums; no unchanged-upstream claim is made.
This adapter does not include YOLOX, pretrained detection weights, reidentification,
appearance embeddings, or a continuously decoded video-tracking pipeline.

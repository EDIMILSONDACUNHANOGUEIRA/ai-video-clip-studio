"""Optional GPU offload (docs/GPU_WORKER.md): the worker-gpu role runs the same verified child
processes as the CPU path (SAM2, Real-ESRGAN, OpenCLIP) with a CUDA device. Every failure makes the
caller run the existing CPU path, and every GPU result goes through the caller's own validation."""

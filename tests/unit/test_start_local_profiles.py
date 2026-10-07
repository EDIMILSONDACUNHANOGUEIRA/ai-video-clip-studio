"""The launcher starts optional services only when the private .env enables them."""

from scripts.start_local import profile_arguments


def test_optional_profiles_follow_the_private_configuration():
    assert profile_arguments({}) == ()
    assert profile_arguments({"STUDIO_DIRECTOR_OLLAMA_ENABLED": "true"}) == ("--profile", "llm")
    assert profile_arguments({"STUDIO_LLM_PROVIDER": "ollama"}) == ("--profile", "llm")
    assert profile_arguments({"STUDIO_MOTION_ENABLED": "true"}) == ("--profile", "motion")
    assert profile_arguments({"STUDIO_MOTION_ENABLED": "TRUE", "STUDIO_DIRECTOR_OLLAMA_ENABLED": "1"}) == (
        "--profile", "llm", "--profile", "motion")
    assert profile_arguments({"STUDIO_MOTION_ENABLED": "no", "STUDIO_DIRECTOR_OLLAMA_ENABLED": None}) == ()
    assert profile_arguments({"STUDIO_GPU_OFFLOAD_ENABLED": "true"}) == ("--profile", "gpu")
    assert profile_arguments({"STUDIO_GENERATIVE_ENABLED": "true", "STUDIO_GPU_OFFLOAD_ENABLED": "false"}) == (
        "--profile", "comfy")


def test_ambiguous_installations_resolve_to_the_one_serving_port_3000():
    from scripts.start_local import choose_project

    main = {"8080/tcp": [{"HostIp": "127.0.0.1", "HostPort": "3000"}], "8081/tcp": [{"HostIp": "127.0.0.1", "HostPort": "8000"}]}
    acceptance = {"8080/tcp": [{"HostIp": "127.0.0.1", "HostPort": "3300"}]}
    assert choose_project([]) == "ai-video-clip-studio"
    assert choose_project([("ai-video-clip-studio-x", acceptance)]) == "ai-video-clip-studio-x"
    assert choose_project([("ai-video-clip-studio-main", main), ("ai-video-clip-studio-acceptance-1", acceptance)]) == "ai-video-clip-studio-main"
    assert choose_project([("ai-video-clip-studio-a", main), ("ai-video-clip-studio-b", main)]) is None
    assert choose_project([("ai-video-clip-studio-a", None), ("ai-video-clip-studio-b", acceptance)]) is None

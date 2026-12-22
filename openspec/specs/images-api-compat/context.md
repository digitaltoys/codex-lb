# Images API compatibility context

## Purpose and scope

codex-lb exposes OpenAI-compatible `/v1/images/*` endpoints and Codex-native
aliases below `/backend-api/codex/images/*`. The native aliases let Codex's
built-in `$imagegen` tool use the same account selection, validation, usage
accounting, and response pipeline as other image clients.

Codex client setup is part of this compatibility boundary. A working server
route is insufficient when a custom-provider gateway hides the image tool
before it makes an HTTP request.

## Codex provider eligibility

Codex has two distinct provider-authentication paths that can make built-in
image generation eligible:

1. A provider with `requires_openai_auth = true` and current authentication
   backed by Codex. This is the path used by the standard codex-lb examples in
   the README; it does not require an actor-authorization header.
2. A provider that deliberately skips OpenAI login with
   `requires_openai_auth = false` and supplies a non-empty
   `x-openai-actor-authorization` entry in `http_headers`.

For the second path, a minimal provider fragment is:

```toml
base_url = "http://127.0.0.1:2455/backend-api/codex"
wire_api = "responses"
requires_openai_auth = false
http_headers = { "x-openai-actor-authorization" = "codex-lb" }
```

The static `codex-lb` value is a non-secret client capability marker. It does
not authenticate requests to codex-lb. A deployment that requires codex-lb API
key authentication must still configure `env_key = "CODEX_LB_API_KEY"` and
provide that credential independently.

## Verified upstream behavior

This contract was checked against `openai/codex` commit
[`0d1733b5e9ea027a0ff9d75cc3e11103f045f1ce`](https://github.com/openai/codex/commit/0d1733b5e9ea027a0ff9d75cc3e11103f045f1ce)
(2026-07-10):

- Codex recognizes the actor-authorized path only when
  `requires_openai_auth` is false and `http_headers` contains a
  case-insensitive, non-empty `x-openai-actor-authorization` entry
  ([source](https://github.com/openai/codex/blob/0d1733b5e9ea027a0ff9d75cc3e11103f045f1ce/codex-rs/model-provider-info/src/lib.rs#L400-L408)).
- Image-tool planning accepts either that actor-authorized path or
  `requires_openai_auth = true` with current Codex-backend authentication. It
  also checks provider image-generation capability and model image input
  modality before exposing the tool
  ([source](https://github.com/openai/codex/blob/0d1733b5e9ea027a0ff9d75cc3e11103f045f1ce/codex-rs/core/src/tools/spec_plan.rs#L372-L399)).
- The standalone image extension applies the corresponding provider eligibility
  checks before registering its tool
  ([source](https://github.com/openai/codex/blob/0d1733b5e9ea027a0ff9d75cc3e11103f045f1ce/codex-rs/ext/image-generation/src/extension.rs#L36-L45)).
- The published Codex configuration schema supports provider `http_headers` as
  a string-to-string map in `config.toml`
  ([configuration reference](https://developers.openai.com/codex/config-reference/)).

These conditions are alternatives. Adding the actor marker to a provider that
keeps `requires_openai_auth = true` does not activate the actor-authorized path.

## Constraints and security boundary

- The marker MUST NOT be described as authentication accepted by codex-lb.
- The marker does not replace `Authorization: Bearer ...` when API-key auth is
  enabled.
- The header value must be non-empty. No secret storage or rotation mechanism is
  appropriate for the static `codex-lb` value.
- The provider `base_url` remains the Codex base, not `/v1`, because the built-in
  image client joins `images/generations` and `images/edits` directly onto it.

## Failure modes and operations

- A `requires_openai_auth = false` provider without the marker does not satisfy
  the actor-authorized eligibility path.
- Provider capability state is initialized for a thread. Start a new Codex
  session after changing provider eligibility settings.
- A missing or invalid codex-lb API key still produces the normal proxy
  authentication error even when the actor marker is present.
- Route-level validation and upstream errors remain governed by the normative
  requirements in [spec.md](./spec.md).

## Example user flow

1. Choose the Codex-backed authentication path documented in the README, or
   configure both `requires_openai_auth = false` and the actor marker.
2. Preserve `env_key = "CODEX_LB_API_KEY"` when the deployment requires it.
3. Start a new CLI or IDE session and invoke `$imagegen`.
4. When the remaining model and feature gates allow the tool, Codex posts to
   `/backend-api/codex/images/generations` or
   `/backend-api/codex/images/edits`; codex-lb handles the request through the
   existing Images compatibility pipeline.

## 운영 포크의 이미지 경로

기준은 v1.23.0이다. 본가를 업데이트할 때 Dockerfile.images의 기반 다이제스트와 복사 대상도 함께 갱신하고 이미지 회귀 시험을 실행한다. 일반 Responses 요청은 변경하지 않는다.

- CODEX_LB_IMAGE_HOSTS 기본값은 auto다. 카탈로그에서 6.3 Astra, 6.2 Sol, 6.1 Terra, 5.5 및 이미지 생성 지원을 명시한 호환 GPT 후보를 버전 내림차순으로 선택한다. 후보는 계정의 실제 사용 권한을 보장하지 않는다. 쉼표로 구분한 모델 ID로 순서를 고정할 수 있다.
- CODEX_LB_IMAGE_AUTO=1이면 생략한 이미지 모델에 한해 카탈로그와 추가 요금표에 모두 존재하는 상위 모델을 선택한다. CODEX_LB_IMAGES_DEFAULT_MODEL은 기본값이다. 자동 선택을 끄려면 CODEX_LB_IMAGE_AUTO=0으로 설정한다.
- CODEX_LB_IMAGE_PRICES는 숫자 버전의 gpt-image 계열 모델을 키로 하고 입력·캐시 입력·출력 순서의 백만 토큰당 달러 단가 배열을 값으로 하는 JSON 객체다. 공식 요금 및 이미지 2 규격과의 호환성을 검증한 후 등록한다. 예를 들어 키별 허용 목록에 새 모델이 없으면 기존 기본값을 유지한다. 실제 비용은 기존 도구 사용량 기반 추정값이다.
- 첫 이벤트 전 호스트나 도구가 명시적으로 거절될 때만 대체한다. 자동 선택한 이미지 모델 자체의 거절은 예약을 해제한 뒤 기본값으로 한 번 재검증한다. 스트림 중단·인증·한도 오류는 여기서 재시도하지 않는다. 스트림 시작 로그는 요청한 조합이며 생성 성공과 구분한다.

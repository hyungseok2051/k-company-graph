# 응답 샘플

모두 `scripts/make_samples.py` 가 **번들 데모 픽스처**(가상 기업 `(주)한빛테크`, 사업자번호 `123-45-67891`)로
실제 서버를 돌려 만든 결과입니다. 실제 기업 데이터가 아닙니다.

| 파일 | 설명 |
|---|---|
| `company.json` | `GET /v1/companies/123-45-67891` — 4소스 병합 응답 (`meta.sources`, `provenance`, `conflicts`, `risk_flags` 포함) |
| `watch_created.json` | `POST /v1/watches` — 기준 스냅샷과 `secret`(샘플에서는 마스킹) |
| `watch_check.json` | `POST /v1/watches/{id}/check` — 폐업 + 새 공시 감지 결과 |
| `webhook_event.json` | 고객 콜백이 받는 실제 HTTP 본문과 서명 헤더 |
| `error_invalid_biz_no.json` | 체크섬 오류 422 응답 |

## 웹훅 본문 구조

```json
{
  "id": "evt_...",
  "type": "company.status_changed",
  "api_version": "2026-12-08",
  "created_at": "2026-12-08T05:12:03+00:00",
  "watch": {"id": "wch_...", "biz_no": "1234567891"},
  "company": {"biz_no": "1234567891", "name": "(주)한빛테크"},
  "data": {"field": "영업상태", "from": "계속사업자", "to": "폐업", "checked_at": "2026-12-08"},
  "attribution": "출처: 금융감독원 OpenDART, ...",
  "livemode": true
}
```

서명 검증 예시는 `README.md` 5절 참고.

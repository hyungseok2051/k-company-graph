# 테스트 결과

실행: `cd work/k-company-graph && python3 -m pytest` (Python 3.12.16, pytest 9.2.0, 네트워크 불필요)

```
144 passed, 4 skipped, 2 warnings in 6.85s
```

- 수집된 테스트: **148개**
- 통과: **144**
- 스킵: **4** — `tests/test_live.py` 의 실계정 호출 테스트. `OPENDART_API_KEY` / `DATA_GO_KR_API_KEY`
  가 없으면 자동 스킵됩니다(체크섬 테스트 1건은 스킵 없이 통과).

## 파일별

| 파일 | 개수 | 검증 내용 |
|---|---|---|
| `test_bizno.py` | 20 | 하이픈/공백/점 정규화, 국세청 체크섬(실제 번호 3건), 선행 0 거부, 길이/문자 오류, `is_valid` |
| `test_health_meta.py` | 8 | `/health`, 요금제(₩99,000·299,000·499,000 / $75·225·375), 소스 준비 상태, OpenAPI 유효성(openapi-spec-validator), 스펙에 키 파라미터 없음, `/v1/usage` |
| `test_auth_quota.py` | 14 | 키 없음/오류 401, 폐기 403, 월 쿼터 429, 분당 레이트리밋 429, 쿼터 헤더, 플랜 게이트(free→disclosures 403), 캐시 우회 pro 전용, 관리자 토큰 fail-closed, 키 해시 저장 |
| `test_merge.py` | 19 | 4소스 병합·필드별 권위, provenance, 소스 간 불일치 보고, 개인 연락처 미노출, 소스 장애 시 degraded 200, 폐업 risk flag, 404/503 구분, free 플랜 소스 스킵, 하이픈 입력, 체크섬 오류 시 업스트림 0콜, corp_code 자동 해석, dart-link 대조, 공시/계약 드릴다운, bulk 플랜 게이트, 데모 모드 |
| `test_watches.py` | 15 | 워치 생성+기준 스냅샷, 상태 변경 이벤트+서명 검증, 중복 미발송, 새 공시/계약, 실패 재시도 기록(3회), 일시 실패 후 성공(2회), 테스트 이벤트, 이벤트 필터, free 워치 1개 제한, 목록/일시정지/삭제, 키별 접근 분리, SSRF·http 콜백 거부, 미해석 기업에서도 등록, 쿼터 2단위 과금, 관리자 일괄 점검 |
| `test_webhook.py` | 21 | 서명 생성/검증, 본문 변조·시크릿 불일치·시간 오차(300초), 페이로드 정규화, 콜백 URL 9종 거부(사설/루프백/링크로컬/비https), http 예외 허용 플래그, 성공/5xx 재시도/410 즉시 중단/타임아웃 |
| `test_cache.py` | 8 | TTL 만료, 무효화, hit/miss 통계, single-flight(동시 5요청=1콜), 두 번째 요청 캐시 사용, 관리자 캐시 초기화, 실패는 캐시 안 됨, Pro refresh |
| `test_adapters.py` | 18 | 국세청 상태 파싱(계속/폐업/미등록/오류), DART 기업개황(연락처 제거·시장 매핑·사업자번호 불일치 거부), DART 상태코드 4종, 공시 정렬, G2B 사업자번호 필터·개인정보 제거, 4가지 응답 봉투 형태 허용, 금융위 bzno 대조, G2B 조회창(5일) 검증, 키 없음 시 업스트림 0콜, 데모 픽스처 |
| `test_secrets.py` | 11 | 응답/헤더/에러에 키 없음, `/health`·OpenAPI 노출 없음, URL redaction, 로그 필터, 하드코딩 키 없음(정규식 스캔), `.env.example` 비밀값 공란, `.env` gitignore, DB에 평문 키 없음, request_id 상관 |
| `test_errors.py` | 9 | 404/405 봉투, 검증 오류 필드 목록, 잘못된 이벤트 타입, 깨진 JSON, 체크섬 코드, bulk 20건 초과, 500 내부 오류 마스킹, 보안 헤더 |
| `test_live.py` | 5 (4 skip) | 실 OpenDART/국세청/금융위 호출(키 필요), 체크섬 |

## 부가 검증

| 항목 | 결과 |
|---|---|
| `python3 -m compileall app scripts` | 통과 |
| `python3 scripts/export_openapi.py` | `openapi.json` 생성 — 20 paths, 29 schemas |
| `python3 scripts/smoke_server.py` | 실제 uvicorn 프로세스 기동 후 `/health`, 키 발급, 통합 조회, 워치 등록, check, `/v1/usage`, 422, 401, openapi 20 paths 모두 정상 |
| `docker build` | **미실행** — 이 작업 환경에 docker 실행 파일이 없습니다. Dockerfile은 `python:3.12-slim` + 비루트 사용자 + `/data` 볼륨 기준으로 작성했고, 동일 코드가 uvicorn 으로 기동 검증되었습니다. |

## 스모크 실행 출력 (데모 모드)

```
health: ok True K-Company Graph
create key: 201 kcg_live_b8b44d39
company: 200 (주)한빛테크 계속사업자 부가가치세 일반과세자 disclosures=3 contracts=1 sources=['ok','ok','ok','ok'] risk=['source_disagreement']
watch: 201 wch_575c83f8a703463aa7fb snapshot.status= 계속사업자 secret_len= 43
check: 200 events= 0 deliveries= []
usage: 200 5 / 25000
invalid checksum: 422 invalid_biz_no_checksum
no key: 401 missing_api_key
openapi: 20 paths
```

> 위 실행은 `KCG_DEMO_MODE=1`(번들 픽스처)이며 실제 기업 데이터가 아닙니다.
> 실키가 있는 환경에서는 `pytest -m live` 로 실 API 3종을 확인할 수 있습니다.

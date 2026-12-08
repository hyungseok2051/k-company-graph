# K-Company Graph 배포 가이드 (한국어)

이 문서는 **키 발급 → 로컬 실행 → Render 배포 → 크론 → Polar 판매 연결** 순서입니다.
모든 소스는 무료 공개 API이고, 서버 비용만 듭니다(개발 단계 0원, 운영 시 월 $7부터).

---

## 0. 준비물

| 항목 | 필요한가 | 비용 |
|---|---|---|
| OpenDART 인증키 (40자) | 공시 기능 사용 시 | 무료 |
| data.go.kr 인증키 | 국세청·금융위·나라장터 기능 | 무료 |
| `KCG_ADMIN_TOKEN` | 키 발급·크론 호출 | 직접 생성 |
| 호스팅 | 운영 시 | Render Starter $7/월 (디스크 포함) |

---

## 1. OpenDART 무료 키 발급 (5분)

1. https://opendart.fss.or.kr 접속 → 회원가입(개인/사업자 모두 무료).
2. 상단 **인증키 신청/관리** → **인증키 신청**.
3. 사용목적에 "기업 정보 조회 서비스 개발" 정도로 적고 신청. 개발용 키는 **즉시 발급**됩니다.
   - 개발용 키: **일 20,000건** 한도 (충분).
   - 운영 키는 사용 사례를 적어 신청하면 한도가 올라갑니다.
4. 발급된 **40자리 키**를 복사 → `OPENDART_API_KEY` 로 사용.

확인:

```bash
curl -s "https://opendart.fss.or.kr/api/company.json?crtfc_key=$OPENDART_API_KEY&corp_code=00126380" | head -c 200
# {"status":"000","message":"정상","corp_code":"00126380","corp_name":"삼성전자(주)",...}
```

- `status: 010` → 등록되지 않은 키, `020` → 요청 한도 초과, `013` → 데이터 없음.

---

## 2. data.go.kr 키 재사용 (10분)

이미 data.go.kr 인증키가 있다면 **새로 발급받지 말고 그 키를 그대로** 쓰세요.
단, 아래 **3개 데이터셋에 각각 활용신청**이 승인되어 있어야 합니다. (운영 자동승인, 보통 즉시)

| 데이터셋 | 식별자 | 쓰임 |
|---|---|---|
| 국세청_사업자등록정보 진위확인 및 상태조회 서비스 | `15081808` | 휴·폐업, 과세유형 |
| 금융위원회_기업기본정보 | `15043184` | 법인등록번호, 대표자, 종업원 수 |
| 조달청_나라장터 공공데이터개방표준서비스 | `15058815` | 사업자번호로 매칭되는 공공계약 |

1. https://www.data.go.kr 로그인 → 각 데이터셋 페이지에서 **활용신청** → 목적 입력 → 신청.
2. **마이페이지 → 데이터활용 → 인증키**에서 **일반 인증키(Decoding)** 값을 복사.
   - Encoding 키는 이미 URL 인코딩된 값이라 이 서버에서는 쓰지 마세요(서버가 자동 인코딩).
3. `DATA_GO_KR_API_KEY` 에 붙여넣기.

확인:

```bash
curl -s -X POST "https://api.odcloud.kr/api/nts-businessman/v1/status?serviceKey=$DATA_GO_KR_API_KEY&returnType=JSON" \
  -H 'content-type: application/json' -d '{"b_no":["1248100998"]}'
# {"status_code":"OK","match_cnt":1,"data":[{"b_stt":"계속사업자","b_stt_cd":"01",...}]}
```

- `SERVICE_KEY_IS_NOT_REGISTERED_ERROR(30)` → 해당 데이터셋 활용신청이 안 된 상태입니다.
- `SERVICE_ACCESS_DENIED_ERROR(20)` → 승인 대기/일시중지 상태를 확인하세요.

---

## 3. 로컬 실행

```bash
cd work/k-company-graph
cp .env.example .env
# .env 편집: OPENDART_API_KEY, DATA_GO_KR_API_KEY 채우기
python3 -c "import secrets;print('KCG_ADMIN_TOKEN='+secrets.token_hex(32))"   # 나온 값을 .env에

pip install -r requirements-dev.txt
uvicorn app.main:app --reload
```

키 없이 화면만 보고 싶으면 `.env` 에 `KCG_DEMO_MODE=1` (번들 픽스처 사용, 외부 호출 없음).

첫 API 키 발급 (관리자 토큰으로):

```bash
KEY=$(curl -s -X POST localhost:8000/v1/admin/keys \
  -H "X-Admin-Token: $KCG_ADMIN_TOKEN" -H 'content-type: application/json' \
  -d '{"label":"my-first-key","plan":"starter"}' | python3 -c 'import sys,json;print(json.load(sys.stdin)["api_key"])')
echo $KEY      # kcg_live_... — 한 번만 보입니다. 금고(비밀번호 관리자)에 보관하세요.

curl -s -H "X-API-Key: $KEY" localhost:8000/v1/companies/124-81-00998 | python3 -m json.tool | head -40
```

> CLI로도 발급: `python -m scripts.create_key --plan starter --label my-first-key`

---

## 4. Docker

```bash
docker build -t k-company-graph .
docker run -d --name kcg -p 8000:8000 \
  --env-file .env \
  -v kcg-data:/data \
  -e KCG_DATABASE_URL=sqlite:////data/kcg.db \
  k-company-graph
curl -s localhost:8000/health
```

- 이미지 안에서 앱은 **비루트 사용자(uid 1001)** 로 돌고, DB는 `/data/kcg.db` 에 저장됩니다.
  컨테이너는 root로 시작해 `docker-entrypoint.sh` 에서 `/data` 소유권을 `kcg` 로 바꾼 뒤 `setpriv` 로 권한을 내리고 uvicorn을 실행합니다(마운트된 볼륨이 root 소유라 build 시점 chown이 가려지는 문제 대응).
- `/data` 볼륨을 반드시 붙이세요. 없으면 재시작 때 키·워치·전송 이력이 사라집니다.

---

## 5. Render 배포

### 5-1. 저장소 올리기

```bash
cd work/k-company-graph
git init && git add . && git commit -m "K-Company Graph MVP"
# GitHub에 빈 저장소를 만든 뒤
git remote add origin https://github.com/<계정>/k-company-graph.git
git push -u origin main
```

`.env` 는 `.gitignore` 에 있어 커밋되지 않습니다(테스트가 이걸 검사합니다).

### 5-2. 웹 서비스 생성

1. https://dashboard.render.com → **New → Web Service** → 저장소 선택.
2. Language: **Docker** (Dockerfile 자동 인식). Region: **Singapore**.
3. Instance type: **Starter** ($7/월). *(Free 플랜은 디스크를 붙일 수 없어 이력이 사라집니다.)*
4. **Advanced → Add Disk**: Name `kcg-data`, Mount Path `/data`, Size `1 GB`.
5. **Environment** 에 아래를 넣습니다.

| Key | Value |
|---|---|
| `KCG_DATABASE_URL` | `sqlite:////data/kcg.db` |
| `OPENDART_API_KEY` | (1번에서 받은 40자) |
| `DATA_GO_KR_API_KEY` | (2번에서 받은 Decoding 키) |
| `KCG_ADMIN_TOKEN` | 길고 무작위한 값 |
| `KCG_G2B_LOOKBACK_DAYS` | `3` |

`render.yaml` 을 쓰면 위 설정이 자동입니다(Branch 연결 후 **New → Blueprint**).

> **디스크 권한**: Render는 영구 디스크를 root 소유로 마운트합니다. 이 이미지는 시작 시 엔트리포인트가 `/data` 소유권을 앱 사용자로 바꾼 뒤 비루트로 내려가므로, SQLite가 첫 쓰기에서 `permission denied` 로 죽지 않습니다.

6. 배포 후 확인: `https://<서비스>.onrender.com/health` → `"status":"ok"`, `"sources"`가 모두 `true`.

### 5-3. 운영 키 발급

```bash
ADMIN=https://<서비스>.onrender.com
curl -s -X POST $ADMIN/v1/admin/keys \
  -H "X-Admin-Token: $KCG_ADMIN_TOKEN" -H 'content-type: application/json' \
  -d '{"label":"customer-acme","plan":"starter"}'
```

플랜 변경은 `POST /v1/admin/keys/{key_id}/revoke` 후 새로 발급하는 방식이 가장 단순합니다.

### 5-4. 0원으로 먼저 띄우기 (Render Free 플랜)

돈을 쓰기 전에 실제 URL로 동작을 확인하려면 Free 플랜 블루프린트를 씁니다.

```bash
cp render.free.yaml render.yaml && git add render.yaml && git commit -m "free blueprint" && git push
```

| 항목 | Free 블루프린트 |
|---|---|
| 플랜 | `plan: free` (월 $0, 유료 디스크·크론 없음) |
| DB 위치 | `sqlite:////tmp/kcg/kcg.db` → **컨테이너 로컬**. 재배포·재시작 시 키·워치 이력 초기화 |
| 캐시 | `/tmp/kcg/cache` |
| 슬립 | 15분 유휴 시 잠들고, 다음 요청에 콜드 스타트(보통 20~50초) |
| 크론 | Render Cron Job은 유료 → 6장의 GitHub Actions schedule로 `/v1/admin/checks/run` 호출 |

- 무료 플랜은 메모리 512MB·단일 인스턴스입니다. API 자체는 가볍게 돌지만 고객 데이터를 오래 보관할 수는 없으니,
  실제 판매 전에는 Starter + 1GB 디스크 구성(`render.yaml`)으로 올리는 것을 전제로 쓰세요.
- Free로 띄운 서비스는 재배포마다 API 키가 새로 발급되어야 합니다(`/v1/admin/keys`).
- 콜드 스타트 때문에 첫 응답이 느리므로 웹훅 수신 테스트에는 적합하지만 상시 서비스용은 아닙니다.

---

## 6. 변경 감지 크론 (필수)

웹훅은 **누군가 `/v1/watches/{id}/check` 또는 `/v1/admin/checks/run` 을 호출할 때** 나갑니다.
서버가 스스로 돌지 않으므로 스케줄러를 붙이세요. 15~60분 간격을 권합니다.

### 방법 A — 외부 스케줄러가 관리자 API 호출 (권장)

Render Cron Job은 **별도 인스턴스**라 웹 서비스의 SQLite 디스크를 공유하지 못합니다.
그래서 크론은 "DB를 직접 만지는 배치"가 아니라 "웹 서비스에 일을 시키는 HTTP 호출"로 거는 게 안전합니다.

```bash
curl -fsS -X POST https://<서비스>.onrender.com/v1/admin/checks/run \
  -H "X-Admin-Token: $KCG_ADMIN_TOKEN" \
  -H 'content-type: application/json' -d '{"limit":200}'
# {"checked":12,"events":3,"delivered":3,"failed":0,"errors":[]}
```

- cron-job.org, GitHub Actions `schedule`, Cloudflare Workers Cron 등 아무거나 사용.
- GitHub Actions 예시:

```yaml
name: kcg-checks
on:
  schedule: [{cron: "*/30 * * * *"}]
jobs:
  run:
    runs-on: ubuntu-latest
    steps:
      - run: |
          curl -fsS -X POST "${{ secrets.KCG_BASE_URL }}/v1/admin/checks/run" \
            -H "X-Admin-Token: ${{ secrets.KCG_ADMIN_TOKEN }}" \
            -H 'content-type: application/json' -d '{"limit":200}'
```

### 방법 B — 서버에서 직접 배치

Postgres로 옮기거나 디스크를 공유할 수 있는 환경(Render Cron + 같은 디스크가 불가능한 경우 Fly Machines 등)이라면:

```bash
python -m scripts.run_checks --limit 200
```

### 점검

```bash
curl -s -H "X-API-Key: $KEY" https://<서비스>.onrender.com/v1/watches | python3 -m json.tool
# last_checked_at 이 최근인지, last_error 가 비어 있는지, delivery_stats.failed 가 0인지 확인
```

---

## 7. Polar.sh 결제 연결

1. https://polar.sh 가입 → Organization 생성 → **한국 정산 정보** 입력(개인/사업자).
2. **Products** 에서 3개 월 구독 상품 생성:

| 상품명 | 가격 | 플랜 id |
|---|---|---|
| K-Company Graph Starter | $75 / month | `starter` |
| K-Company Graph Pro | $225 / month | `pro` |
| K-Company Graph Business | $375 / month | `business` |

3. 각 상품 설명에 엔드포인트·쿼터·문서 링크(`/docs`)를 넣습니다.
4. 고객 결제 확인 → `POST /v1/admin/keys` 로 키 발급 → 이메일로 전달.
   *(자동화: Polar 웹훅 `subscription.created/updated/canceled` 를 받는 엔드포인트를 추가해
   키 발급·플랜 변경·폐기를 처리하면 됩니다. MVP에서는 수동/스크립트로 충분합니다.)*
5. Polar 웹훅을 쓸 경우 서명 검증은 Polar 문서의 `webhook-id/timestamp/signature` 헤더 규격을 따르세요.

국내 결제를 붙이려면 토스·포트원 계정이 별도로 필요합니다(한국 사업자 등록 전제).

---

## 8. 운영 체크리스트

- [ ] `/health` 의 `sources` 4개가 모두 `true` (키가 살아 있는지)
- [ ] `/v1/usage` 로 고객별 쿼터 소진 추이 확인
- [ ] `/v1/watches/{id}/deliveries` 에서 `failed` 비율 확인 (고객 콜백이 죽은 경우가 대부분)
- [ ] OpenDART `020`(한도 초과) 로그 → 조회 패턴 확인, 캐시 TTL 늘리기
- [ ] 나라장터 `resultCode 30`(키 권한) → 활용신청 상태 확인
- [ ] 로그에 `crtfc_key=` / `serviceKey=` 원문이 없는지 (redactor가 마스킹하지만 확인)
- [ ] `/data/kcg.db` 백업 (Render 디스크 스냅샷 또는 `sqlite3 .backup`)

권장 알림: `/health` 5분 간격 모니터링, `failed` 전송이 3건 연속이면 알림.

---

## 9. 문제 해결

| 증상 | 원인 | 해결 |
|---|---|---|
| `503 sources_unconfigured` | 키 미설정 | `.env` 또는 Render Environment 에 키 입력 후 재시작 |
| `409 dart_not_linked` | DART 고유번호 미연결 | 이름으로 자동 해석 실패. `POST /v1/companies/{biz_no}/dart-link` 로 직접 연결 |
| `404 company_not_found` | 어느 소스에도 없는 번호 | 체크섬은 맞지만 미등록 사업자. 번호 재확인 |
| `422 invalid_biz_no_checksum` | 오타 | 체크섬 계산 실패. 원본 번호 확인 |
| `429 upstream_rate_limited` | 소스 한도 | `KCG_CACHE_TTL_*` 늘리기, 운영계정 신청 |
| `429 quota_exceeded` | 고객 월 쿼터 | 플랜 상향 또는 `POST /v1/admin/keys/{id}/reset-quota` |
| 웹훅이 안 옴 | 크론 미설정 / 콜백 4xx | 6번 크론 확인, `deliveries` 에서 응답코드 확인 |
| DART `010` | 키 오타/만료 | 인증키 재확인 |

---

## 10. 비용

| 항목 | 비용 |
|---|---|
| OpenDART 키 | 0원 |
| data.go.kr 키 | 0원 |
| Render Starter + 1GB 디스크 | 약 $7/월 |
| Polar.sh 수수료 | 결제액의 5% + $0.50 |
| 도메인(선택) | 연 1~2만원 |

즉 **고객 1명(Starter $75)** 만 붙어도 서버비를 덮습니다.

"""파이프라인 이름표(Asset) 모음 — DAG 간 실행 순서의 유일한 연결 고리.

Asset 은 데이터도 접속 정보도 아닌 **문자열 이름표**다. 생산자 DAG 의 마지막
태스크가 성공하면 이 이름표에 '갱신됨' 이벤트가 기록되고(asset_event),
그 이름표를 schedule 로 구독하는 DAG 가 실행된다.

의존 순서 (앞이 성공해야 뒤가 출발):

    corp_list ──▶ company ──▶ report_meta ──▶ report_origin
                                          └─▶ fin_stmt ──▶ derived_calc_metrics

양쪽 DAG 파일이 반드시 **이 모듈의 상수를 import** 해서 쓴다 — 문자열을
직접 쓰면 오타 하나로 연결이 조용히 끊긴다 (에러도 안 난다).
"""
from airflow.sdk import Asset

CORP_LIST_ASSET = Asset("dart://corp_list")        # dart_corp_list 가 찍는다
COMPANY_ASSET = Asset("dart://company")            # dart_company 가 찍는다
REPORT_META_ASSET = Asset("dart://report_meta")    # dart_report_meta 가 찍는다
FIN_STMT_ASSET = Asset("dart://fin_stmt")          # dart_fin_stmt 가 찍는다

# 시세는 공시 체인과 별개 뿌리다 (소스가 다르고 스케줄도 다르다).
# 나중에 밸류에이션 DAG 가 [FIN_STMT_ASSET, DAILY_STOCK_ASSET] 둘 다 구독한다.
DAILY_STOCK_ASSET = Asset("market://daily_stock")  # market_daily_stock 가 찍는다

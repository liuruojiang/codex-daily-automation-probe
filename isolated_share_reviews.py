"""Native exact share-source descriptor for the isolated verified 002671 observation."""

REVIEW_002671 = {
    "symbol": "002671",
    "date": "2026-11-26",
    "announcement_id": "AN202611301832215549",
    "total_shares": 561590846,
    "em_row_sha256": "81691583e9d713629346ccaff7e95e4e16cfd9c7e13e9c149bc89e754fcdb6fe",
    "pdf_url": "https://pdf.dfcfw.com/pdf/H2_AN202611301832215549_1.pdf",
    "pdf_sha256": "c8f6eea2efeebfbbcbc1d824f64a260bfac494fe3d7f1ea0e9fca2785a6babf1",
    "pdf_bytes": 108050,
    "limited_before": 10164523,
    "limited_after": 10183273,
    "unlimited_before": 551426323,
    "unlimited_after": 551407573,
    "transferred": 18750,
}


def bind_verified_zero_total_event():
    from scripts import share_change_source

    native = share_change_source._zero_change_review

    def exact_source(symbol):
        return REVIEW_002671.copy() if symbol == REVIEW_002671["symbol"] else native(symbol)

    share_change_source._zero_change_review = exact_source

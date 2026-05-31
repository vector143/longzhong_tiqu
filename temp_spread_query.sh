#!/bin/bash
# Batch query spread analysis statistics
MYSQL_CMD="mysql -h 140.207.239.100 -u InRe_Internal -pInRe@123456 -D investment_research --default-character-set=utf8mb4 -N"

echo "=============================================================="
echo "  价差品种对数据质量统计 (price_type='adj')"
echo "=============================================================="
echo ""

# Query each pair
query_pair() {
  local pair="$1" s1="$2" s2="$3" ratio="$4"
  $MYSQL_CMD -e "
SELECT
    '$pair' as pair,
    COUNT(*) as total_rows,
    MIN(trade_date) as start_date,
    MAX(trade_date) as end_date,
    SUM(CASE WHEN zscore IS NULL THEN 1 ELSE 0 END) as zscore_null,
    SUM(CASE WHEN percentile IS NULL THEN 1 ELSE 0 END) as percentile_null,
    SUM(CASE WHEN ma20 IS NULL THEN 1 ELSE 0 END) as ma20_null,
    SUM(CASE WHEN ma60 IS NULL THEN 1 ELSE 0 END) as ma60_null,
    SUM(CASE WHEN is_rollover = 1 THEN 1 ELSE 0 END) as rollover_days,
    ROUND(AVG(spread_value), 4) as avg_spread,
    ROUND(STDDEV(spread_value), 4) as std_spread,
    ROUND(MIN(spread_value), 4) as min_spread,
    ROUND(MAX(spread_value), 4) as max_spread
FROM finreport_spread_analysis
WHERE symbol1 = '$s1' AND symbol2 = '$s2' AND ratio_type = '$ratio' AND price_type = 'adj';
"
}

# Run all 14 pairs sequentially
{
  query_pair "TA-SC"        "TA" "SC" "price_1_10"
  query_pair "EG-SC"        "EG" "SC" "price_1_10_eg_sc"
  query_pair "L-MA"         "L"  "MA" "price_1_3_l_ma"
  query_pair "AU-CU"        "AU" "CU" "price_100_1"
  query_pair "AU-AG"        "AU" "AG" "price_15_1_au_ag"
  query_pair "BU-SC"        "BU" "SC" "price_1_6_bu_sc"
  query_pair "EG-TA"        "EG" "TA" "price_1_1"
  query_pair "L-PP"         "L"  "PP" "price_1_1"
  query_pair "UR-MA"        "UR" "MA" "price_1_1"
  query_pair "BR-RU"        "BR" "RU" "price_1_1_br_ru"
  query_pair "PF-TA"        "PF" "TA" "processing"
  query_pair "FU-LU"        "FU" "LU" "price_1_1"
  query_pair "J-JM"         "J"  "JM" "processing"
  query_pair "RB-I_J"       "RB" "I_J" "processing"
} | awk -F'\t' 'BEGIN {
    printf "%-10s | %6s | %12s | %12s | %5s | %8s | %5s | %5s | %7s | %12s | %12s | %12s | %12s\n",
           "Pair", "Rows", "Start", "End", "zNul", "pctNul", "m20N", "m60N", "Roll", "AvgSprd", "StdSprd", "MinSprd", "MaxSprd"
    printf "%-10s-+-%6s-+-%12s-+-%12s-+-%5s-+-%8s-+-%5s-+-%5s-+-%7s-+-%12s-+-%12s-+-%12s-+-%12s\n",
           "----------", "------", "------------", "------------", "-----", "--------", "-----", "-----", "-------", "------------", "------------", "------------", "------------"
}
{
    printf "%-10s | %6s | %12s | %12s | %5s | %8s | %5s | %5s | %7s | %12s | %12s | %12s | %12s\n",
           $1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13
}'

echo ""
echo "=============================================================="
echo "  Price Type 分布"
echo "=============================================================="
echo ""

$MYSQL_CMD -e "
SELECT symbol1, symbol2, ratio_type, price_type, COUNT(*) as cnt
FROM finreport_spread_analysis
GROUP BY symbol1, symbol2, ratio_type, price_type
ORDER BY symbol1, symbol2;
" | awk -F'\t' 'BEGIN {
    printf "%-6s | %-6s | %-20s | %-10s | %8s\n", "Sym1", "Sym2", "RatioType", "PriceType", "Count"
    printf "%-6s-+-%-6s-+-%20s-+-%10s-+-%8s\n", "------", "------", "--------------------", "----------", "--------"
}
{
    printf "%-6s | %-6s | %-20s | %-10s | %8s\n", $1, $2, $3, $4, $5
}'

echo ""
echo "=============================================================="
echo "  查询完成"
echo "=============================================================="

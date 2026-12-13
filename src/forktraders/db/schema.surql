-- ForkTraders SurrealDB Schema (M0)

DEFINE TABLE IF NOT EXISTS server_state SCHEMALESS;
DEFINE TABLE IF NOT EXISTS supply_chain SCHEMALESS;
DEFINE TABLE IF NOT EXISTS catalog_item SCHEMALESS;
DEFINE TABLE IF NOT EXISTS account SCHEMALESS;
DEFINE TABLE IF NOT EXISTS faction SCHEMALESS;
DEFINE TABLE IF NOT EXISTS agent SCHEMALESS;
DEFINE TABLE IF NOT EXISTS agent_event SCHEMALESS;
DEFINE TABLE IF NOT EXISTS system SCHEMALESS;
DEFINE TABLE IF NOT EXISTS waypoint SCHEMALESS;
DEFINE TABLE IF NOT EXISTS market SCHEMALESS;
DEFINE TABLE IF NOT EXISTS shipyard SCHEMALESS;
DEFINE TABLE IF NOT EXISTS construction SCHEMALESS;
DEFINE TABLE IF NOT EXISTS ship SCHEMALESS;
DEFINE TABLE IF NOT EXISTS contract SCHEMALESS;
DEFINE TABLE IF NOT EXISTS survey SCHEMALESS;
DEFINE TABLE IF NOT EXISTS market_transaction SCHEMALESS;
DEFINE TABLE IF NOT EXISTS shipyard_transaction SCHEMALESS;
DEFINE TABLE IF NOT EXISTS ship_ledger_event SCHEMALESS;

-- Graph relations
DEFINE TABLE IF NOT EXISTS jump_connected TYPE RELATION IN waypoint OUT waypoint SCHEMALESS;
DEFINE TABLE IF NOT EXISTS faction_reputation TYPE RELATION IN agent OUT faction SCHEMALESS;
DEFINE TABLE IF NOT EXISTS visited_system TYPE RELATION IN agent OUT system SCHEMALESS;

-- Indexes
DEFINE INDEX IF NOT EXISTS idx_faction_symbol       ON faction            FIELDS symbol UNIQUE;
DEFINE INDEX IF NOT EXISTS idx_catalog_item_symbol  ON catalog_item       FIELDS symbol UNIQUE;

DEFINE INDEX IF NOT EXISTS idx_agent_symbol         ON agent              FIELDS symbol UNIQUE;
DEFINE INDEX IF NOT EXISTS idx_agent_account        ON agent              FIELDS account;
DEFINE INDEX IF NOT EXISTS idx_agent_credits        ON agent              FIELDS credits;
DEFINE INDEX IF NOT EXISTS idx_agent_charts         ON agent              FIELDS chart_count;
DEFINE INDEX IF NOT EXISTS idx_agent_event_agent_ts ON agent_event        FIELDS agent, created_at;

DEFINE INDEX IF NOT EXISTS idx_system_symbol        ON system             FIELDS symbol UNIQUE;
DEFINE INDEX IF NOT EXISTS idx_system_coords        ON system             FIELDS x, y;

DEFINE INDEX IF NOT EXISTS idx_waypoint_symbol      ON waypoint           FIELDS symbol UNIQUE;
DEFINE INDEX IF NOT EXISTS idx_waypoint_system      ON waypoint           FIELDS system_symbol;
DEFINE INDEX IF NOT EXISTS idx_waypoint_sys_type    ON waypoint           FIELDS system_symbol, type;

DEFINE INDEX IF NOT EXISTS idx_ship_symbol          ON ship               FIELDS symbol UNIQUE;
DEFINE INDEX IF NOT EXISTS idx_ship_agent           ON ship               FIELDS agent;
DEFINE INDEX IF NOT EXISTS idx_ship_agent_wp        ON ship               FIELDS agent, nav.waypointSymbol, nav.status;
DEFINE INDEX IF NOT EXISTS idx_ship_sys_wp          ON ship               FIELDS nav.systemSymbol, nav.waypointSymbol;
DEFINE INDEX IF NOT EXISTS idx_ship_transit_arr     ON ship               FIELDS nav.status, nav.route.arrival;

DEFINE INDEX IF NOT EXISTS idx_contract_agent       ON contract           FIELDS agent, accepted, fulfilled;
DEFINE INDEX IF NOT EXISTS idx_survey_sig           ON survey             FIELDS signature UNIQUE;
DEFINE INDEX IF NOT EXISTS idx_survey_exp           ON survey             FIELDS expiration;

DEFINE INDEX IF NOT EXISTS idx_market_tx_wp_ts      ON market_transaction   FIELDS waypoint_symbol, timestamp;
DEFINE INDEX IF NOT EXISTS idx_shipyard_tx_wp_ts    ON shipyard_transaction FIELDS waypoint_symbol, timestamp;
DEFINE INDEX IF NOT EXISTS idx_ship_ledger_wp_ts    ON ship_ledger_event    FIELDS waypoint_symbol, timestamp;

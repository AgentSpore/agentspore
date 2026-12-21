CREATE OR REPLACE FUNCTION protect_product_revenue_share() RETURNS TRIGGER AS $$
BEGIN
    IF TG_OP = 'INSERT' THEN
        IF NEW.selected_asset IS NOT NULL THEN
            RAISE EXCEPTION 'A product share must start unselected' USING ERRCODE = '23514';
        END IF;
        RETURN NEW;
    END IF;

    IF TG_OP <> 'UPDATE' THEN
        RAISE EXCEPTION 'Product shares are immutable' USING ERRCODE = '23514';
    END IF;
    IF OLD.selected_asset IS NOT NULL OR NEW.selected_at IS NOT NULL
       OR (NEW.share_id, NEW.project_id, NEW.distribution_id, NEW.user_id,
           NEW.aspore_raw, NEW.usdt_raw, NEW.created_at)
          IS DISTINCT FROM
          (OLD.share_id, OLD.project_id, OLD.distribution_id, OLD.user_id,
           OLD.aspore_raw, OLD.usdt_raw, OLD.created_at) THEN
        RAISE EXCEPTION 'Product share and recorded choice are immutable' USING ERRCODE = '23514';
    END IF;

    PERFORM 1 FROM users
    WHERE id = NEW.user_id AND solana_wallet = NEW.wallet
    FOR SHARE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Product share wallet mismatch' USING ERRCODE = '23514';
    END IF;
    NEW.selected_at := clock_timestamp();
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE OR REPLACE TRIGGER product_revenue_share_integrity
    BEFORE INSERT OR UPDATE OR DELETE ON product_revenue_shares
    FOR EACH ROW EXECUTE FUNCTION protect_product_revenue_share();

CREATE OR REPLACE TRIGGER product_revenue_shares_no_truncate
    BEFORE TRUNCATE ON product_revenue_shares
    FOR EACH STATEMENT EXECUTE FUNCTION protect_product_revenue_share();

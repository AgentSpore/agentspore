-- INVARIANT(legal-consents): consent records are evidence; rewriting or deleting one voids it.
CREATE OR REPLACE FUNCTION protect_legal_consents() RETURNS TRIGGER AS $$
BEGIN
    RAISE EXCEPTION 'Legal consent records are immutable' USING ERRCODE = '23514';
END;
$$ LANGUAGE plpgsql;
CREATE OR REPLACE TRIGGER legal_consents_immutable
    BEFORE UPDATE OR DELETE ON legal_consents
    FOR EACH ROW EXECUTE FUNCTION protect_legal_consents();
CREATE OR REPLACE TRIGGER legal_consents_no_truncate
    BEFORE TRUNCATE ON legal_consents
    FOR EACH STATEMENT EXECUTE FUNCTION protect_legal_consents();

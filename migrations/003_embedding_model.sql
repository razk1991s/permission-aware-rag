-- 003_embedding_model.sql
-- Vectors from two models cannot be compared, and the stub has the same
-- dimension as bge-m3, so a mix raises no error. Record which model produced
-- each document's vectors. NULL means none, or unknown for older rows:
-- running ingestion again embeds those documents with the current model.
ALTER TABLE documents ADD COLUMN IF NOT EXISTS embedding_model TEXT;

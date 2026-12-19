"""olo.memory — the X1 memory foundation (specification §5): the business vault, business
commitments, outcome records, the counterparty timeline, both banks' documents and scoped recall.

``schema``                the tables in olo.db and their migration
``provenance``            the five provenance labels and a stored signal's label
``vault``                 the owner, owner-stated facts, the business profile and business-local
                          time, and the executor's enforced configuration read in place
``business_commitments``  what the business promised a counterparty (derived, versioned); its writer
                          is olo.promises
``outcomes``              outcome records, and their two renderings (full; de-identified)
``documents``             each bank's Hindsight documents, and the business bank's gate
``timeline``              a counterparty's complete timeline, and exact read by handle
``recall``                semantic recall scoped by code to one counterparty or the business,
                          each item labelled with its provenance
``mental_models``         the business bank's mental models
"""

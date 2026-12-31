# Noon Support Request — KSA FBN Warehouse Access and API Visibility

> Status: draft only. Do not send until the account owner reviews the placeholders and confirms the correct Seller Lab support channel.  
> Purpose: obtain written clarification; this is not an authorization to create listings, inventory or inbound shipments.

**Subject:** KSA FBN eligibility and warehouse assignment — Seller API returns no warehouses or inventory

Dear Noon Partner Support,

We are preparing a small KSA pilot for traditional men's headwear (Shemagh / Ghutrah) under our China-based legal entity and would like to confirm the current FBN eligibility and account configuration before making any purchase or shipment commitment.

**Seller/account details**
- Legal entity: [Exact registered legal entity name]
- Seller ID: [Seller ID]
- Seller Lab registered email: [Account email]
- Market: Saudi Arabia (KSA)
- Noon API Project: [Project code, if support requires it]

**What we have verified through the authenticated Seller API on 31 December 2026**
1. Authentication and the identity check succeed.
2. The warehouse-list endpoint returns an empty `warehouses` array with no pagination cursor, both without filters and with the following fulfillment-system filters: `FBN`, `FBN_KSA`, `FBN_SA`, and `NOON_FBN`.
3. Three KSA FBN reports were generated successfully and reached `COMPLETE`; each downloaded successfully but contained only the CSV header and zero data rows:
   - FBN inventory detail: `EXP4HBOZFCIG`
   - FBN inventory ledger summary: `EXP445QLAEQO`
   - FBN inventory aging: `EXP4ENVSCIYE`
4. We have not created any product listing, offer, price, inventory record, ASN or shipment.

**Please confirm in writing:**
1. Is FBN currently enabled and contractually active for this Seller ID in KSA?
2. Has a KSA FBN warehouse been assigned to this Seller ID? If yes, please provide the warehouse code, location, accepted product categories and inbound appointment procedure.
3. If no warehouse is assigned, what onboarding, approval, contract or Seller Lab action is still required?
4. Does the current API Project / Service Account have permission to read the Seller ID's FBN warehouse directory, inventory reports and inbound shipment/ASN records?
5. If the account is FBN-eligible but has not yet sent inventory, is an empty inventory report expected? Which endpoint or Seller Lab page should we use to verify warehouse assignment before the first inbound shipment?
6. Are Shemagh / Ghutrah textile products accepted by the relevant KSA FBN warehouse, and what packaging, barcode, dimension, weight and labeling rules apply?
7. Please share the current KSA FBN service annex, fee schedule and inbound preparation guide applicable to this Seller ID.

We will not place a bulk purchase order or ship stock to an FBN warehouse until we receive confirmation of eligibility, warehouse assignment, importer-of-record and VAT responsibilities, and the applicable service terms.

Thank you.

Best regards,  
[Authorized account representative]

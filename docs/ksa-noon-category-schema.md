# Noon KSA Shemagh / Ghutra Category Schema

> Retrieved from the authenticated Noon Content API on 2026-12-31.
> This is a schema snapshot, not a product submission or approval.

## Verified category codes

| Internal candidate | Noon category code | Attribute count | Mandatory attributes |
|---|---|---:|---|
| Red/White Shemagh | `apparel-traditional_wear-shemagh` | 51 | `product_title`, `department` |
| White Ghutrah | `apparel-traditional_wear-ghatra` | 53 | `product_title`, `department` |

Both categories were returned by Noon Content API category discovery. The API returned 6,815 categories in the discovery response.

## Relevant optional attributes

The following are present in both category schemas unless noted:

| Attribute code | API type | Operational use |
|---|---|---|
| `material` | SELECT | Select only after verifying actual fiber/material. `cotton` is a valid option. |
| `material_composition` | TEXT | Record evidence-backed composition, e.g. exact percentages only after a lab report or supplier evidence. |
| `weave_type` | SELECT | Options include `woven`, `machine_weave`, `powerloom`, `handloom`, `knitted`. Select only what the sample proves. |
| `colour_family` | SELECT | Valid values include `red`, `white`, `multicolour`, etc. |
| `colour_name` | TEXT | More precise seller-facing colour description. |
| `country_of_origin` | SELECT | Must match verifiable origin documents; do not infer from supplier location. |
| `product_length`, `product_width_depth`, `product_height` | METRIC | Product dimensions, not packed shipping dimensions. |
| `product_weight` | METRIC | Physical product weight, not the final FBN shipping weight. |
| `shipping_length`, `shipping_width_depth`, `shipping_height` | METRIC | Packed shipping dimensions measured after final packaging. |
| `shipping_weight` | METRIC | Noon FBN shipping weight must follow the current classification and packaging-weight rule. |
| `gtin`, `mpn` | TEXT | Use only real manufacturer identifiers; never invent a barcode/GTIN. |
| `label_size` / `size` | TEXT | Ghatra includes `size`; use actual label/size convention. |

## Listing preparation rules

1. The category schema marks only `product_title` and `department` as mandatory for these two categories. Optional fields should not be treated as API-mandatory.
2. Product facts must still be accurate even when the API marks an attribute optional. Material, origin, weave, dimensions, weight and care instructions must be based on the actual sample or reliable documents.
3. The product master currently has two draft candidates:
   - `SHEMAGH-RW-CAND-001` — Red/White Shemagh Candidate (spec pending).
   - `GHUTRAH-WH-CAND-001` — White Ghutrah Candidate (spec pending).
4. Both drafts currently lack verified physical dimensions and weight. Do not submit a Noon product draft or create an Offer until samples are measured and mandatory content is complete.
5. FBN shipping weight is calculated separately: physical product weight + Noon packaging allowance for the selected size tier, rounded to the nearest 50 g. The selected tier must be verified against dimensions and maximum weight.

## Sources

- Noon Content API `POST /content/v1/categories/list` (authenticated read-only discovery).
- Noon Content API `POST /content/v1/categories/attributes/list` for the two category codes.
- Noon Seller Help Center: [FBN outbound fee and inventory removal calculation in KSA](https://helpcenter.noon.partners/en/category/fulfilled-by-noon-fbn/how-to-calculate-the-fbn-outbound-fee-and-the-inventory-removal-fee-in-ksa).

No product, Offer, price, inventory, ASN or shipment was created or modified during this schema discovery.

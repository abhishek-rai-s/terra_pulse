# Soil texture and aquifer classification

## Data sources

TerraPulse uses local WRIS-derived GeoPackages. The files are not downloaded or replaced by the analysis:

- `data/Shapefiles/INDIA_SOIL_TEXTURE.gpkg`
  - Layer: `INDIA_SOIL_TEXTURE`
  - CRS: `EPSG:32643`
  - Geometry: `MultiPolygon`
  - Classification fields: `DN`, `Soil_Texture`, `Description`
- `data/Shapefiles/INDIA_AQUIFER.gpkg`
  - Layer: `INDIA_AQUIFER`
  - CRS: `EPSG:4326`
  - Geometry: `MultiPolygon`
  - Classification fields: `Aquifer`, `Sub_Aquifer`

Both profiles are integrated into the existing Site Profile / Soil Profile panel. Spatial calculations use `EPSG:7755` as the equal-area analysis CRS.

Site Profile also reads `data/Shapefiles/INDIA_AESR.gpkg`, layer `INDIA_AESR`
(`EPSG:4326`), supplied as the ICAR agro-ecological sub-regions of India. The source's
`soil_type` labels are grouped across sub-regions, with areas calculated in `EPSG:7755`
against the full AOI. Overlap between different soil types is excluded from both categories;
ambiguous, missing and unmapped areas are reported separately. The soil-type chart and
prominent-soil-type card use these regional classifications; they are not site-specific soil
measurements. Sub-regions themselves are not displayed. Add a colour to
`soil_types` in `backend/config/soil_aquifer_classification.json` if the source introduces
a new soil-type label. Rerun Site Profile after updating the application; cached land-cover
cells are reused.

The four prominent-category cards have interpretation buttons. All interpretation text lives in
`backend/config/soil_aquifer_classification.json`: `land_cover_interpretations` (keyed by TerraPulse
land-cover class ID, 1–9), `soil_type_interpretations` (keyed by the exact source `soil_type` label),
and the existing soil and aquifer interpretations. Empty soil-type entries show placeholder text.
Rerun Site Profile after editing so cached summaries pick up the new text.

After Site Profile completes, Soil texture and Major aquifers can be switched on in the map legend. Both maps are clipped to the AOI and are static across timeline years. The major-aquifer chart and map use the same shades for subtypes of each principal aquifer. Conflicting overlaps and unmapped areas are shown separately. Run Site Profile again to update older cached summaries to the current major-aquifer accounting; cached land-cover cells are reused.

The download panel offers polygon shapefiles for soil and major aquifers, with WGS84 projection and UTF-8 encoding. Class attributes are included in the DBF.

## Soil texture hierarchy

The source `DN` values are preserved:

| Source value | WRIS category | Source description |
|---|---|---|
| 0 | Data Not Available | DATA NOT AVAILABLE |
| 1 | Fine Texture | Loamy clay, Clay, sandy clay, silty clay, sandy clay |
| 2 | Medium Texture | Loam, silt loam, silt, sandy loam |
| 3 | Coarse Texture | Loamy sand, sand |
| 4 | Rocky and Non-Soil | Rocky, other non-soil categories (builtup, waterbody) |

Source-defined Data Not Available, null/missing attributes and AOI areas with no intersecting polygon are kept separate. The source has no null soil classification values or invalid soil geometries at implementation time.

## Aquifer hierarchy

The principal field is `Aquifer` and the major/sub-type field is `Sub_Aquifer`. The source is authoritative for spelling and parent-child relationships. Current principal values include Alluvium, Basalt, Basement Gneissic Complex, Charnockite, Gneiss, Granite, Intrusive, Khondalites, Laterite, Limestone, Quartzite, Sandstone, Schist, Shale and Unclassified.

WRIS labels with variants in spacing, spelling or capitalization are preserved and are not silently merged. The current source has 40 aquifer features and 3 invalid geometries. Invalid geometries are repaired with Shapely `make_valid`; repair details are returned in the API source metadata.

## Missing and overlap handling

- Valid classification
- Source-defined Data Not Available / Unclassified
- Null or missing source attributes
- Unmapped Area
- Ambiguous Overlap

Overlapping polygons with conflicting labels are assigned to no conflicting class. Ambiguous overlap area is reported separately and excluded from mapped category allocations. Where only the same label overlaps, no ambiguity is introduced.

## Area method

For each AOI, the backend validates and transforms the geometry, transforms source polygons to `EPSG:7755`, repairs invalid geometries, filters/partitions spatially, and intersects source polygons with the AOI. Areas are reported in square kilometres and hectares. Every percentage uses total AOI area as the denominator.

The reconciliation invariants are:

- `Total AOI Area = Mapped Area + Unmapped Area`
- Soil categories, null/missing and source Data Not Available do not double-count overlap areas.
- Major aquifer areas exclude both conflicting principal and conflicting subtype overlap; overlap is reported separately rather than assigned by source priority.

## Interpretation limits

Soil and aquifer interpretations are general qualitative descriptions, not measurements of infiltration, hydraulic conductivity, yield, recharge, water quality or groundwater availability.
When a major aquifer has no specific interpretation, its principal aquifer's general interpretation is shown instead.

USDA and WRIS texture terminology are not identical. Sandy loam is grouped under WRIS Medium Texture, loamy clay is retained as supplied, and Rocky and Non-Soil is a combined WRIS category rather than a USDA/FAO texture class.

WRIS and CGWB labels are not assumed to be code-equivalent. CGWB codes are not assigned. Basement Gneissic Complex is not renamed to Banded Gneissic Complex.

## References

- [USDA NRCS Soil Survey Manual - Chapter 3](https://www.nrcs.usda.gov/sites/default/files/2022-09/SSM-ch3.pdf)
- [USDA NRCS National Agronomy Manual](https://www.nrcs.usda.gov/sites/default/files/2022-10/National-Agronomy-Manual.pdf)
- [NSDI Data Content Standards - Soils](https://www.nsdiclearinghouse.gov/erdas-apollo/nsdiportal/meetings/DataContentStandards.pdf)
- [FAO Soil and Water](https://www.fao.org/4/R4082E/r4082e03.htm)
- [FAO Physical Properties of Soil](https://www.fao.org/soils-portal/soil-survey/soil-properties/physical-properties/en/)
- [ICAR-NBSS&LUP Training Manual](https://icar-nbsslup.org.in/wp-content/uploads/2021/Training_manuals/NBSS%26LUP_TrainingManual.pdf)
- [ICAR-NBSS&LUP Publications 2023](https://icar-nbsslup.org.in/wp-content/uploads/2024/Publication/NBSS%26LUP_2023.pdf)
- [CGWB - Ground Water Resource Estimation Committee (GEC-2015)](https://cgwb.gov.in/cgwbpnm/public/uploads/documents/168621514943769050file.pdf)
- [CGWB - Dynamic Ground Water Resources of India, 2023](https://cgwb.gov.in/cgwbpnm/public/uploads/documents/17014272111704550895file.pdf)

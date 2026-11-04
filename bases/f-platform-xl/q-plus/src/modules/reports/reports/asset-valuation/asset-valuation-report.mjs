import { noCheck } from '../common/range-checks.mjs';
import { computeAssetValuation } from './asset-valuation-compute.mjs';
import { ASSET_VALUATION_CSV_HEADER, assetValuationCsvRecords } from './asset-valuation-csv.mjs';
import { ASSET_VALUATION_PARAM_SPECS, checkAssetCategoryExists } from './asset-valuation-params.mjs';

/** Descriptor of `reports.asset_valuation`: valuation of the fleet by category. */
export const ASSET_VALUATION_REPORT = Object.freeze({
  name: 'asset_valuation',
  paginated: true,
  paramSpecs: ASSET_VALUATION_PARAM_SPECS,
  checkRanges: noCheck,
  checkEntities: checkAssetCategoryExists,
  compute: computeAssetValuation,
  csvHeader: () => ASSET_VALUATION_CSV_HEADER,
  csvRecords: assetValuationCsvRecords,
});

import pytest

from svaga_orch.frontend_check import check_typescript
from svaga_orch.parsing import ParseError


def test_section_type_error_is_rejected_before_gate():
    with pytest.raises(ParseError, match="TypeScript compilation failed"):
        check_typescript('import { Product } from "./api"; function ProductsSection(){ const p: Product = {price: "1200"}; return <div>{p.price}</div>; } export default ProductsSection;',
                         'export interface Product { price: number; }')


def test_two_sections_and_nullable_fields_compile():
    check_typescript('import { Product } from "./api"; function ProductsSection(){ const p: Product = {price:1200, notes:null}; return <div>{String(Number(p.price))}<input value={p.notes ?? ""} readOnly /></div>; } function SuppliersSection(){ return <div>Suppliers</div>; } export default function App(){return <><ProductsSection/><SuppliersSection/></>}',
                     'export interface Product { price: number; notes?: string | null; }')


def test_unrequested_fixed_decimals_rejected():
    from svaga_contracts import build_contract
    from svaga_contracts.examples import INVENTORY_SPEC
    from svaga_orch.frontend_check import check_numeric_formatting
    contract=build_contract(INVENTORY_SPEC)
    with pytest.raises(ParseError, match="Unrequested fixed-decimal"):
        check_numeric_formatting("price.toFixed(2)", contract)
    check_numeric_formatting("String(Number(price))", contract)
    spec=INVENTORY_SPEC.model_copy(deep=True)
    spec.acceptance[0].description += " Display numbers with two decimal places."
    check_numeric_formatting("price.toFixed(2)", build_contract(spec))

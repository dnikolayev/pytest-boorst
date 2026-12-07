//! Guarded single-pass CPython 3.14 AST assertion rewriter for pytest 9.1.1 and 9.2.0.
#![allow(clippy::collapsible_if)]

use crate::locations::{LocationPlan, MAX_BATCH_VISITS, MAX_DEPTH, Schema, coordinate, dictionary};
use pyo3::ffi;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyInt, PyList, PyString, PyTuple};
use std::collections::{HashMap, HashSet};

const BINOPS: [(&str, &str); 23] = [
    ("BitOr", "|"),
    ("BitXor", "^"),
    ("BitAnd", "&"),
    ("LShift", "<<"),
    ("RShift", ">>"),
    ("Add", "+"),
    ("Sub", "-"),
    ("Mult", "*"),
    ("Div", "/"),
    ("FloorDiv", "//"),
    ("Mod", "%%"),
    ("Eq", "=="),
    ("NotEq", "!="),
    ("Lt", "<"),
    ("LtE", "<="),
    ("Gt", ">"),
    ("GtE", ">="),
    ("Pow", "**"),
    ("Is", "is"),
    ("IsNot", "is not"),
    ("In", "in"),
    ("NotIn", "not in"),
    ("MatMult", "@"),
];

const UNARYOPS: [(&str, &str); 4] = [
    ("Not", "not "),
    ("Invert", "~"),
    ("USub", "-"),
    ("UAdd", "+"),
];

#[derive(Clone, Copy)]
enum StmtField {
    Body,
    Orelse,
    Finalbody,
}

struct FieldKeys {
    loc: [Py<PyString>; 4],
    body: Py<PyString>,
    orelse: Py<PyString>,
    finalbody: Py<PyString>,
    name: Py<PyString>,
    asname: Py<PyString>,
    names: Py<PyString>,
    test: Py<PyString>,
    targets: Py<PyString>,
    value: Py<PyString>,
    id: Py<PyString>,
    ctx: Py<PyString>,
    func: Py<PyString>,
    args: Py<PyString>,
    keywords: Py<PyString>,
    arg: Py<PyString>,
    attr: Py<PyString>,
    op: Py<PyString>,
    values: Py<PyString>,
    operand: Py<PyString>,
    left: Py<PyString>,
    right: Py<PyString>,
    ops: Py<PyString>,
    comparators: Py<PyString>,
    elts: Py<PyString>,
    keys: Py<PyString>,
    exc: Py<PyString>,
    cause: Py<PyString>,
}

impl FieldKeys {
    fn stmt_field(&self, which: StmtField) -> &Py<PyString> {
        match which {
            StmtField::Body => &self.body,
            StmtField::Orelse => &self.orelse,
            StmtField::Finalbody => &self.finalbody,
        }
    }
}

struct ConstPool {
    builtins: Py<PyString>,
    py_builtins: Py<PyString>,
    pytest_rewrite: Py<PyString>,
    pytest_ar: Py<PyString>,
    locals: Py<PyString>,
    assertion_error: Py<PyString>,
    empty_str: Py<PyString>,
    append: Py<PyString>,
    saferepr: Py<PyString>,
    should_repr_global_name: Py<PyString>,
    format_boolop: Py<PyString>,
    call_reprcompare: Py<PyString>,
    format_assertmsg: Py<PyString>,
    format_explanation: Py<PyString>,
    assert_vars: Vec<(String, Py<PyString>)>,
    py_keys: Vec<(String, Py<PyString>)>,
    format_vars: Vec<Py<PyString>>,
    int_zero: Py<PyInt>,
    int_one: Py<PyInt>,
}

struct Markers<'py> {
    ctx_load: Bound<'py, PyAny>,
    ctx_store: Bound<'py, PyAny>,
    op_and: Bound<'py, PyAny>,
    op_or: Bound<'py, PyAny>,
    op_not: Bound<'py, PyAny>,
    op_in: Bound<'py, PyAny>,
    op_mod: Bound<'py, PyAny>,
    op_add: Bound<'py, PyAny>,
}

pub(crate) struct RewriterAssets {
    ast_tp_new: ffi::newfunc,
    empty_tuple: Py<PyTuple>,
    keys: FieldKeys,
    consts: ConstPool,
    module_idx: usize,
    expr_stmt_idx: usize,
    import_from_idx: usize,
    import_idx: usize,
    alias_idx: usize,
    func_def_idx: usize,
    async_func_def_idx: usize,
    class_def_idx: usize,
    for_idx: usize,
    async_for_idx: usize,
    while_idx: usize,
    if_idx: usize,
    with_idx: usize,
    async_with_idx: usize,
    match_idx: usize,
    match_case_idx: usize,
    try_idx: usize,
    try_star_idx: usize,
    except_handler_idx: usize,
    assert_idx: usize,
    assign_idx: usize,
    raise_idx: usize,
    constant_idx: usize,
    name_idx: usize,
    named_expr_idx: usize,
    bool_op_idx: usize,
    unary_op_idx: usize,
    bin_op_idx: usize,
    call_idx: usize,
    keyword_idx: usize,
    starred_idx: usize,
    attribute_idx: usize,
    compare_idx: usize,
    tuple_idx: usize,
    list_idx: usize,
    dict_idx: usize,
    if_exp_idx: usize,
    load_idx: usize,
    store_idx: usize,
    and_idx: usize,
    or_idx: usize,
    not_idx: usize,
    in_idx: usize,
    mod_idx: usize,
    add_idx: usize,
    unary_ops: Vec<Option<&'static str>>,
    bin_ops: Vec<Option<&'static str>>,
}

#[derive(Clone)]
struct Loc<'py>([Bound<'py, PyInt>; 4]);

#[derive(Clone)]
struct CallKeyword<'py> {
    kw_dict: Bound<'py, PyDict>,
    arg: Option<(String, Bound<'py, PyString>)>,
    value: ExprNode<'py>,
}

#[derive(Clone)]
struct ExprNode<'py> {
    raw: Bound<'py, PyAny>,
    schema_idx: usize,
    loc: Loc<'py>,
    walrus_targets: Vec<String>,
    kind: ExprKind<'py>,
}

#[derive(Clone)]
enum ExprKind<'py> {
    Name {
        id: String,
        id_py: Bound<'py, PyString>,
    },
    NamedExpr {
        target_dict: Bound<'py, PyDict>,
        target_id: String,
        target_id_py: Bound<'py, PyString>,
    },
    BoolOp {
        is_or: bool,
        values: Vec<ExprNode<'py>>,
    },
    UnaryOp {
        op: Bound<'py, PyAny>,
        prefix: &'static str,
        operand: Box<ExprNode<'py>>,
    },
    BinOp {
        left: Box<ExprNode<'py>>,
        op: Bound<'py, PyAny>,
        symbol: &'static str,
        right: Box<ExprNode<'py>>,
    },
    Call {
        func: Box<ExprNode<'py>>,
        args: Vec<ExprNode<'py>>,
        keywords: Vec<CallKeyword<'py>>,
    },
    Starred {
        value: Box<ExprNode<'py>>,
        ctx: Bound<'py, PyAny>,
    },
    AttributeLoad {
        value: Box<ExprNode<'py>>,
        attr: String,
        attr_py: Bound<'py, PyString>,
    },
    Compare {
        comp_dict: Bound<'py, PyDict>,
        left: Box<ExprNode<'py>>,
        ops: Vec<(Bound<'py, PyAny>, &'static str)>,
        comparators: Vec<ExprNode<'py>>,
    },
    Other,
}

struct AssertIr<'py> {
    loc: Loc<'py>,
    test: ExprNode<'py>,
    msg: Option<Bound<'py, PyAny>>,
}

enum StmtItem<'py> {
    Keep(Bound<'py, PyAny>),
    Assert(Box<AssertIr<'py>>),
}

enum PlanOp<'py> {
    PushScope,
    PopScope,
    RewriteList {
        owner_dict: Bound<'py, PyDict>,
        field: StmtField,
        items: Vec<StmtItem<'py>>,
        insert_imports: Option<(usize, Bound<'py, PyInt>)>,
    },
}

enum ContainerWork<'py> {
    Node(Bound<'py, PyAny>, usize, usize),
    PopScope,
}

enum RetainedWork<'py> {
    Visit(Bound<'py, PyAny>, usize),
    Exit(usize),
}

struct VisitOut<'py> {
    expr: Bound<'py, PyAny>,
    name_id: Option<String>,
    expl: String,
}

#[inline]
fn set_attr(dict: &Bound<'_, PyDict>, key: &Py<PyString>, val: *mut ffi::PyObject) -> PyResult<()> {
    let rc = unsafe { ffi::PyDict_SetItem(dict.as_ptr(), key.as_ptr(), val) };
    if rc != 0 {
        return Err(PyErr::fetch(dict.py()));
    }
    Ok(())
}

fn alloc_raw<'py>(
    py: Python<'py>,
    tp_new: ffi::newfunc,
    empty_tuple: &Py<PyTuple>,
    schema: &Schema,
) -> PyResult<Bound<'py, PyAny>> {
    let ty_ptr = schema.ty.bind(py).as_type_ptr();
    let raw = unsafe { tp_new(ty_ptr, empty_tuple.as_ptr(), std::ptr::null_mut()) };
    unsafe { Bound::from_owned_ptr_or_err(py, raw) }
}

fn extract_loc<'py>(locations: &[Option<Bound<'py, PyAny>>; 4]) -> Option<Loc<'py>> {
    let l0 = locations[0].as_ref()?.cast::<PyInt>().ok()?.clone();
    let l1 = locations[1].as_ref()?.cast::<PyInt>().ok()?.clone();
    let l2 = locations[2].as_ref()?.cast::<PyInt>().ok()?.clone();
    let l3 = locations[3].as_ref()?.cast::<PyInt>().ok()?.clone();
    if !locations[0].as_ref()?.is_exact_instance_of::<PyInt>()
        || !locations[1].as_ref()?.is_exact_instance_of::<PyInt>()
        || !locations[2].as_ref()?.is_exact_instance_of::<PyInt>()
        || !locations[3].as_ref()?.is_exact_instance_of::<PyInt>()
    {
        return None;
    }
    Some(Loc([l0, l1, l2, l3]))
}

fn field_by_name<'a, 'py>(
    schema: &Schema,
    fields: &'a [Option<Bound<'py, PyAny>>],
    name: &str,
) -> Option<&'a Bound<'py, PyAny>> {
    let &idx = schema.field_indices.get(name)?;
    fields.get(idx)?.as_ref()
}

fn walrus_in_later(id: &str, later: &[ExprNode<'_>]) -> bool {
    later
        .iter()
        .any(|node| node.walrus_targets.iter().any(|target| target == id))
}

impl RewriterAssets {
    pub(crate) fn try_new(
        py: Python<'_>,
        schemas: &[Schema],
        loc_keys: &[Py<PyString>; 4],
    ) -> PyResult<Option<Self>> {
        let mut by_name = HashMap::with_capacity(schemas.len());
        for (idx, schema) in schemas.iter().enumerate() {
            let name = schema.ty.bind(py).name()?.to_str()?.to_owned();
            by_name.insert(name, idx);
        }
        let get = |name: &str| -> Option<usize> { by_name.get(name).copied() };

        let Some(ast_idx) = get("AST") else {
            return Ok(None);
        };
        let raw_new = unsafe {
            ffi::PyType_GetSlot(schemas[ast_idx].ty.bind(py).as_type_ptr(), ffi::Py_tp_new)
        };
        if raw_new.is_null() {
            return Ok(None);
        }
        let ast_tp_new: ffi::newfunc = unsafe { std::mem::transmute(raw_new) };
        let empty_tuple = PyTuple::empty(py).unbind();

        let (
            Some(load_idx),
            Some(store_idx),
            Some(and_idx),
            Some(or_idx),
            Some(not_idx),
            Some(in_idx),
            Some(mod_idx),
            Some(add_idx),
            Some(module_idx),
            Some(expr_stmt_idx),
            Some(import_from_idx),
            Some(import_idx),
            Some(alias_idx),
            Some(func_def_idx),
            Some(async_func_def_idx),
            Some(class_def_idx),
            Some(for_idx),
            Some(async_for_idx),
            Some(while_idx),
            Some(if_idx),
            Some(with_idx),
            Some(async_with_idx),
            Some(match_idx),
            Some(match_case_idx),
            Some(try_idx),
            Some(try_star_idx),
            Some(except_handler_idx),
            Some(assert_idx),
            Some(assign_idx),
            Some(raise_idx),
            Some(constant_idx),
            Some(name_idx),
            Some(named_expr_idx),
            Some(bool_op_idx),
            Some(unary_op_idx),
            Some(bin_op_idx),
            Some(call_idx),
            Some(keyword_idx),
            Some(starred_idx),
            Some(attribute_idx),
            Some(compare_idx),
            Some(tuple_idx),
            Some(list_idx),
            Some(dict_idx),
            Some(if_exp_idx),
        ) = (
            get("Load"),
            get("Store"),
            get("And"),
            get("Or"),
            get("Not"),
            get("In"),
            get("Mod"),
            get("Add"),
            get("Module"),
            get("Expr"),
            get("ImportFrom"),
            get("Import"),
            get("alias"),
            get("FunctionDef"),
            get("AsyncFunctionDef"),
            get("ClassDef"),
            get("For"),
            get("AsyncFor"),
            get("While"),
            get("If"),
            get("With"),
            get("AsyncWith"),
            get("Match"),
            get("match_case"),
            get("Try"),
            get("TryStar"),
            get("ExceptHandler"),
            get("Assert"),
            get("Assign"),
            get("Raise"),
            get("Constant"),
            get("Name"),
            get("NamedExpr"),
            get("BoolOp"),
            get("UnaryOp"),
            get("BinOp"),
            get("Call"),
            get("keyword"),
            get("Starred"),
            get("Attribute"),
            get("Compare"),
            get("Tuple"),
            get("List"),
            get("Dict"),
            get("IfExp"),
        )
        else {
            return Ok(None);
        };

        let mut unary_ops = vec![None; schemas.len()];
        for (name, prefix) in UNARYOPS {
            let Some(op_idx) = get(name) else {
                return Ok(None);
            };
            unary_ops[op_idx] = Some(prefix);
        }
        let mut bin_ops = vec![None; schemas.len()];
        for (name, symbol) in BINOPS {
            let Some(op_idx) = get(name) else {
                return Ok(None);
            };
            bin_ops[op_idx] = Some(symbol);
        }

        let intern = |s: &str| PyString::intern(py, s).unbind();
        let keys = FieldKeys {
            loc: std::array::from_fn(|i| loc_keys[i].clone_ref(py)),
            body: intern("body"),
            orelse: intern("orelse"),
            finalbody: intern("finalbody"),
            name: intern("name"),
            asname: intern("asname"),
            names: intern("names"),
            test: intern("test"),
            targets: intern("targets"),
            value: intern("value"),
            id: intern("id"),
            ctx: intern("ctx"),
            func: intern("func"),
            args: intern("args"),
            keywords: intern("keywords"),
            arg: intern("arg"),
            attr: intern("attr"),
            op: intern("op"),
            values: intern("values"),
            operand: intern("operand"),
            left: intern("left"),
            right: intern("right"),
            ops: intern("ops"),
            comparators: intern("comparators"),
            elts: intern("elts"),
            keys: intern("keys"),
            exc: intern("exc"),
            cause: intern("cause"),
        };

        let assert_vars = (0..128)
            .map(|i| {
                let s = format!("@py_assert{i}");
                let p = PyString::new(py, &s).unbind();
                (s, p)
            })
            .collect();
        let py_keys = (0..128)
            .map(|i| {
                let k = format!("py{i}");
                let fmt = format!("%(py{i})s");
                let p = PyString::new(py, &k).unbind();
                (fmt, p)
            })
            .collect();
        let format_vars = (0..64)
            .map(|i| PyString::new(py, &format!("@py_format{i}")).unbind())
            .collect();

        let consts = ConstPool {
            builtins: intern("builtins"),
            py_builtins: PyString::new(py, "@py_builtins").unbind(),
            pytest_rewrite: PyString::new(py, "_pytest.assertion.rewrite").unbind(),
            pytest_ar: PyString::new(py, "@pytest_ar").unbind(),
            locals: intern("locals"),
            assertion_error: intern("AssertionError"),
            empty_str: intern(""),
            append: intern("append"),
            saferepr: intern("_saferepr"),
            should_repr_global_name: intern("_should_repr_global_name"),
            format_boolop: intern("_format_boolop"),
            call_reprcompare: intern("_call_reprcompare"),
            format_assertmsg: intern("_format_assertmsg"),
            format_explanation: intern("_format_explanation"),
            assert_vars,
            py_keys,
            format_vars,
            int_zero: 0i32.into_pyobject(py)?.unbind(),
            int_one: 1i32.into_pyobject(py)?.unbind(),
        };

        Ok(Some(Self {
            ast_tp_new,
            empty_tuple,
            keys,
            consts,
            module_idx,
            expr_stmt_idx,
            import_from_idx,
            import_idx,
            alias_idx,
            func_def_idx,
            async_func_def_idx,
            class_def_idx,
            for_idx,
            async_for_idx,
            while_idx,
            if_idx,
            with_idx,
            async_with_idx,
            match_idx,
            match_case_idx,
            try_idx,
            try_star_idx,
            except_handler_idx,
            assert_idx,
            assign_idx,
            raise_idx,
            constant_idx,
            name_idx,
            named_expr_idx,
            bool_op_idx,
            unary_op_idx,
            bin_op_idx,
            call_idx,
            keyword_idx,
            starred_idx,
            attribute_idx,
            compare_idx,
            tuple_idx,
            list_idx,
            dict_idx,
            if_exp_idx,
            load_idx,
            store_idx,
            and_idx,
            or_idx,
            not_idx,
            in_idx,
            mod_idx,
            add_idx,
            unary_ops,
            bin_ops,
        }))
    }

    fn alloc_markers<'py>(&self, py: Python<'py>, plan: &LocationPlan) -> PyResult<Markers<'py>> {
        Ok(Markers {
            ctx_load: alloc_raw(
                py,
                self.ast_tp_new,
                &self.empty_tuple,
                &plan.schemas[self.load_idx],
            )?,
            ctx_store: alloc_raw(
                py,
                self.ast_tp_new,
                &self.empty_tuple,
                &plan.schemas[self.store_idx],
            )?,
            op_and: alloc_raw(
                py,
                self.ast_tp_new,
                &self.empty_tuple,
                &plan.schemas[self.and_idx],
            )?,
            op_or: alloc_raw(
                py,
                self.ast_tp_new,
                &self.empty_tuple,
                &plan.schemas[self.or_idx],
            )?,
            op_not: alloc_raw(
                py,
                self.ast_tp_new,
                &self.empty_tuple,
                &plan.schemas[self.not_idx],
            )?,
            op_in: alloc_raw(
                py,
                self.ast_tp_new,
                &self.empty_tuple,
                &plan.schemas[self.in_idx],
            )?,
            op_mod: alloc_raw(
                py,
                self.ast_tp_new,
                &self.empty_tuple,
                &plan.schemas[self.mod_idx],
            )?,
            op_add: alloc_raw(
                py,
                self.ast_tp_new,
                &self.empty_tuple,
                &plan.schemas[self.add_idx],
            )?,
        })
    }

    #[inline]
    fn is_stmt_container(&self, idx: usize) -> bool {
        idx == self.func_def_idx
            || idx == self.async_func_def_idx
            || idx == self.class_def_idx
            || idx == self.for_idx
            || idx == self.async_for_idx
            || idx == self.while_idx
            || idx == self.if_idx
            || idx == self.with_idx
            || idx == self.async_with_idx
            || idx == self.match_idx
            || idx == self.match_case_idx
            || idx == self.try_idx
            || idx == self.try_star_idx
            || idx == self.except_handler_idx
    }

    #[inline]
    fn is_scope_node(&self, idx: usize) -> bool {
        idx == self.func_def_idx || idx == self.async_func_def_idx || idx == self.class_def_idx
    }

    #[inline]
    fn alloc<'py>(
        &self,
        py: Python<'py>,
        plan: &LocationPlan,
        schema_idx: usize,
    ) -> PyResult<(Bound<'py, PyAny>, Bound<'py, PyDict>)> {
        let obj = alloc_raw(
            py,
            self.ast_tp_new,
            &self.empty_tuple,
            &plan.schemas[schema_idx],
        )?;
        let raw_dict = unsafe { ffi::PyObject_GenericGetDict(obj.as_ptr(), std::ptr::null_mut()) };
        let dict = unsafe { Bound::from_owned_ptr_or_err(py, raw_dict)? }.cast_into::<PyDict>()?;
        Ok((obj, dict))
    }

    #[inline]
    fn stamp_loc(&self, dict: &Bound<'_, PyDict>, loc: &Loc<'_>) -> PyResult<()> {
        for i in 0..4 {
            set_attr(dict, &self.keys.loc[i], loc.0[i].as_ptr())?;
        }
        Ok(())
    }

    fn make_import<'py>(
        &self,
        py: Python<'py>,
        plan: &LocationPlan,
        mod_name: &Py<PyString>,
        asname: &Py<PyString>,
        lineno: &Bound<'py, PyInt>,
    ) -> PyResult<Bound<'py, PyAny>> {
        let (alias_obj, alias_dict) = self.alloc(py, plan, self.alias_idx)?;
        set_attr(&alias_dict, &self.keys.name, mod_name.as_ptr())?;
        set_attr(&alias_dict, &self.keys.asname, asname.as_ptr())?;
        set_attr(&alias_dict, &self.keys.loc[0], lineno.as_ptr())?;
        set_attr(
            &alias_dict,
            &self.keys.loc[1],
            self.consts.int_zero.as_ptr(),
        )?;

        let names = PyList::new(py, [alias_obj])?;
        let (imp_obj, imp_dict) = self.alloc(py, plan, self.import_idx)?;
        set_attr(&imp_dict, &self.keys.names, names.as_ptr())?;
        set_attr(&imp_dict, &self.keys.loc[0], lineno.as_ptr())?;
        set_attr(&imp_dict, &self.keys.loc[1], self.consts.int_zero.as_ptr())?;
        Ok(imp_obj)
    }

    #[inline]
    fn make_name_load<'py>(
        &self,
        py: Python<'py>,
        plan: &LocationPlan,
        markers: &Markers<'py>,
        id_ptr: *mut ffi::PyObject,
        loc: &Loc<'py>,
    ) -> PyResult<Bound<'py, PyAny>> {
        let (obj, dict) = self.alloc(py, plan, self.name_idx)?;
        set_attr(&dict, &self.keys.id, id_ptr)?;
        set_attr(&dict, &self.keys.ctx, markers.ctx_load.as_ptr())?;
        self.stamp_loc(&dict, loc)?;
        Ok(obj)
    }

    #[inline]
    fn make_name_store<'py>(
        &self,
        py: Python<'py>,
        plan: &LocationPlan,
        markers: &Markers<'py>,
        id_ptr: *mut ffi::PyObject,
        loc: &Loc<'py>,
    ) -> PyResult<Bound<'py, PyAny>> {
        let (obj, dict) = self.alloc(py, plan, self.name_idx)?;
        set_attr(&dict, &self.keys.id, id_ptr)?;
        set_attr(&dict, &self.keys.ctx, markers.ctx_store.as_ptr())?;
        self.stamp_loc(&dict, loc)?;
        Ok(obj)
    }

    #[inline]
    fn make_constant<'py>(
        &self,
        py: Python<'py>,
        plan: &LocationPlan,
        val_ptr: *mut ffi::PyObject,
        loc: &Loc<'py>,
    ) -> PyResult<Bound<'py, PyAny>> {
        let (obj, dict) = self.alloc(py, plan, self.constant_idx)?;
        set_attr(&dict, &self.keys.value, val_ptr)?;
        self.stamp_loc(&dict, loc)?;
        Ok(obj)
    }

    #[inline]
    fn make_assign<'py>(
        &self,
        py: Python<'py>,
        plan: &LocationPlan,
        targets: &Bound<'py, PyList>,
        val_ptr: *mut ffi::PyObject,
        loc: &Loc<'py>,
    ) -> PyResult<Bound<'py, PyAny>> {
        let (obj, dict) = self.alloc(py, plan, self.assign_idx)?;
        set_attr(&dict, &self.keys.targets, targets.as_ptr())?;
        set_attr(&dict, &self.keys.value, val_ptr)?;
        self.stamp_loc(&dict, loc)?;
        Ok(obj)
    }

    #[inline]
    fn make_attribute_load<'py>(
        &self,
        py: Python<'py>,
        plan: &LocationPlan,
        markers: &Markers<'py>,
        val_ptr: *mut ffi::PyObject,
        attr_ptr: *mut ffi::PyObject,
        loc: &Loc<'py>,
    ) -> PyResult<Bound<'py, PyAny>> {
        let (obj, dict) = self.alloc(py, plan, self.attribute_idx)?;
        set_attr(&dict, &self.keys.value, val_ptr)?;
        set_attr(&dict, &self.keys.attr, attr_ptr)?;
        set_attr(&dict, &self.keys.ctx, markers.ctx_load.as_ptr())?;
        self.stamp_loc(&dict, loc)?;
        Ok(obj)
    }

    #[inline]
    fn make_call<'py>(
        &self,
        py: Python<'py>,
        plan: &LocationPlan,
        func_ptr: *mut ffi::PyObject,
        args: &Bound<'py, PyList>,
        keywords: &Bound<'py, PyList>,
        loc: &Loc<'py>,
    ) -> PyResult<Bound<'py, PyAny>> {
        let (obj, dict) = self.alloc(py, plan, self.call_idx)?;
        set_attr(&dict, &self.keys.func, func_ptr)?;
        set_attr(&dict, &self.keys.args, args.as_ptr())?;
        set_attr(&dict, &self.keys.keywords, keywords.as_ptr())?;
        self.stamp_loc(&dict, loc)?;
        Ok(obj)
    }

    #[inline]
    fn make_helper<'py>(
        &self,
        py: Python<'py>,
        plan: &LocationPlan,
        markers: &Markers<'py>,
        helper_name: &Py<PyString>,
        args: &[Bound<'py, PyAny>],
        loc: &Loc<'py>,
    ) -> PyResult<Bound<'py, PyAny>> {
        let py_name =
            self.make_name_load(py, plan, markers, self.consts.pytest_ar.as_ptr(), loc)?;
        let attr = self.make_attribute_load(
            py,
            plan,
            markers,
            py_name.as_ptr(),
            helper_name.as_ptr(),
            loc,
        )?;
        let args_list = PyList::new(py, args)?;
        let kw_list = PyList::empty(py);
        self.make_call(py, plan, attr.as_ptr(), &args_list, &kw_list, loc)
    }

    #[inline]
    fn make_builtin<'py>(
        &self,
        py: Python<'py>,
        plan: &LocationPlan,
        markers: &Markers<'py>,
        builtin_name: &Py<PyString>,
        loc: &Loc<'py>,
    ) -> PyResult<Bound<'py, PyAny>> {
        let b_name =
            self.make_name_load(py, plan, markers, self.consts.py_builtins.as_ptr(), loc)?;
        self.make_attribute_load(
            py,
            plan,
            markers,
            b_name.as_ptr(),
            builtin_name.as_ptr(),
            loc,
        )
    }

    pub(crate) fn rewrite_module<'py>(
        &self,
        py: Python<'py>,
        plan: &LocationPlan,
        module: &Bound<'py, PyAny>,
        is_920: bool,
    ) -> PyResult<Option<usize>> {
        let version = py.version_info();
        if version.major != 3 || version.minor != 14 {
            return Ok(None);
        }
        if !plan.valid_classes(py)? {
            return Ok(None);
        }
        let Some(&mod_type_idx) = plan.indices.get(&(module.get_type_ptr() as usize)) else {
            return Ok(None);
        };
        if mod_type_idx != self.module_idx {
            return Ok(None);
        }
        let Some(mod_dict) = dictionary(py, module)? else {
            return Ok(None);
        };
        for (key, _) in mod_dict.iter() {
            if !key.is_exact_instance_of::<PyString>() {
                return Ok(None);
            }
            let Ok(k) = key.cast::<PyString>() else {
                return Ok(None);
            };
            let Ok(s) = k.to_str() else {
                return Ok(None);
            };
            if s == "_fields" || s == "_attributes" || s == "docstring" {
                return Ok(None);
            }
        }
        let mod_schema = &plan.schemas[self.module_idx];
        let Some((mod_fields, _)) = mod_schema.values(py, &mod_dict) else {
            return Ok(None);
        };
        let Some(body_any) = field_by_name(mod_schema, &mod_fields, "body") else {
            return Ok(None);
        };
        if !body_any.is_exact_instance_of::<PyList>() {
            return Ok(None);
        }
        let mod_body = body_any.cast::<PyList>()?;
        if mod_body.is_empty() {
            let mut empty_visits = 0usize;
            if !self.preflight_other_container_fields(
                py,
                plan,
                mod_schema,
                &mod_fields,
                &["body"],
                0,
                &mut empty_visits,
            )? {
                return Ok(None);
            }
            return Ok(Some(0));
        }

        // Scan docstring & __future__ preamble on Module.body.
        let mut expect_docstring = true;
        let mut pos = 0usize;
        let body_len = mod_body.len();
        for stmt in mod_body.iter() {
            let Some(&stmt_idx) = plan.indices.get(&(stmt.get_type_ptr() as usize)) else {
                return Ok(None);
            };
            if expect_docstring && stmt_idx == self.expr_stmt_idx {
                let Some(stmt_dict) = dictionary(py, &stmt)? else {
                    return Ok(None);
                };
                let expr_schema = &plan.schemas[self.expr_stmt_idx];
                let Some((expr_fields, _)) = expr_schema.values(py, &stmt_dict) else {
                    return Ok(None);
                };
                if let Some(val) = field_by_name(expr_schema, &expr_fields, "value") {
                    if plan.indices.get(&(val.get_type_ptr() as usize)) == Some(&self.constant_idx)
                    {
                        let Some(c_dict) = dictionary(py, val)? else {
                            return Ok(None);
                        };
                        let c_schema = &plan.schemas[self.constant_idx];
                        let Some((c_fields, _)) = c_schema.values(py, &c_dict) else {
                            return Ok(None);
                        };
                        if let Some(c_val) = field_by_name(c_schema, &c_fields, "value") {
                            if c_val.is_exact_instance_of::<PyString>() {
                                let Ok(doc_str) = c_val.cast::<PyString>()?.to_str() else {
                                    return Ok(None);
                                };
                                if doc_str.contains("PYTEST_DONT_REWRITE") {
                                    return Ok(Some(0));
                                }
                                expect_docstring = false;
                                pos += 1;
                                continue;
                            }
                        }
                    }
                }
            } else if stmt_idx == self.import_from_idx {
                let Some(imp_dict) = dictionary(py, &stmt)? else {
                    return Ok(None);
                };
                let imp_schema = &plan.schemas[self.import_from_idx];
                let Some((imp_fields, _)) = imp_schema.values(py, &imp_dict) else {
                    return Ok(None);
                };
                let module_ok = field_by_name(imp_schema, &imp_fields, "module").is_some_and(|m| {
                    m.is_exact_instance_of::<PyString>()
                        && m.cast::<PyString>().ok().and_then(|s| s.to_str().ok())
                            == Some("__future__")
                });
                let level_ok = field_by_name(imp_schema, &imp_fields, "level").is_some_and(|l| {
                    l.is_exact_instance_of::<PyInt>() && l.extract::<i64>().ok() == Some(0)
                });
                if module_ok && level_ok {
                    pos += 1;
                    continue;
                }
            }
            break;
        }

        let anchor_index = if pos < body_len { pos } else { body_len - 1 };
        let anchor_item = mod_body.get_item(anchor_index)?;
        let Some(&anchor_idx) = plan.indices.get(&(anchor_item.get_type_ptr() as usize)) else {
            return Ok(None);
        };
        let Some(anchor_dict) = dictionary(py, &anchor_item)? else {
            return Ok(None);
        };
        let anchor_schema = &plan.schemas[anchor_idx];
        let Some((anchor_fields, anchor_locs)) = anchor_schema.values(py, &anchor_dict) else {
            return Ok(None);
        };
        let import_lineno = if anchor_idx == self.func_def_idx {
            let Some(decos_any) = field_by_name(anchor_schema, &anchor_fields, "decorator_list")
            else {
                return Ok(None);
            };
            if !decos_any.is_exact_instance_of::<PyList>() {
                return Ok(None);
            }
            let decos = decos_any.cast::<PyList>()?;
            if !decos.is_empty() {
                let first_deco = decos.get_item(0)?;
                let Some(&deco_idx) = plan.indices.get(&(first_deco.get_type_ptr() as usize))
                else {
                    return Ok(None);
                };
                let Some(deco_dict) = dictionary(py, &first_deco)? else {
                    return Ok(None);
                };
                let Some((_, deco_locs)) = plan.schemas[deco_idx].values(py, &deco_dict) else {
                    return Ok(None);
                };
                let Some(l0) = &deco_locs[0] else {
                    return Ok(None);
                };
                if !l0.is_exact_instance_of::<PyInt>() {
                    return Ok(None);
                }
                l0.cast::<PyInt>()?.clone()
            } else {
                let Some(l0) = &anchor_locs[0] else {
                    return Ok(None);
                };
                if !l0.is_exact_instance_of::<PyInt>() {
                    return Ok(None);
                }
                l0.cast::<PyInt>()?.clone()
            }
        } else {
            let Some(l0) = &anchor_locs[0] else {
                return Ok(None);
            };
            if !l0.is_exact_instance_of::<PyInt>() {
                return Ok(None);
            }
            l0.cast::<PyInt>()?.clone()
        };

        // Phase 1: Atomic preflight over statement containers, retained fields, and Assert trees.
        let mut ops = Vec::<PlanOp<'py>>::new();
        let mut total_visits = 0usize;
        let mut seen_named_exprs = HashSet::<usize>::new();
        let mut stack = vec![ContainerWork::Node(module.clone(), self.module_idx, 0)];
        let mut seen_containers = HashSet::<usize>::new();

        while let Some(work) = stack.pop() {
            let (node, schema_idx, depth) = match work {
                ContainerWork::PopScope => {
                    if !is_920 {
                        ops.push(PlanOp::PopScope);
                    }
                    continue;
                }
                ContainerWork::Node(node, idx, depth) => (node, idx, depth),
            };
            total_visits = total_visits.saturating_add(1);
            if depth > MAX_DEPTH
                || total_visits > MAX_BATCH_VISITS
                || !seen_containers.insert(node.as_ptr() as usize)
            {
                return Ok(None);
            }
            if self.is_scope_node(schema_idx) {
                if !is_920 {
                    ops.push(PlanOp::PushScope);
                }
                stack.push(ContainerWork::PopScope);
            }

            let dict = if schema_idx == self.module_idx && node.is(module) {
                mod_dict.clone()
            } else {
                let Some(d) = dictionary(py, &node)? else {
                    return Ok(None);
                };
                d
            };
            let schema = &plan.schemas[schema_idx];
            let Some((fields, locs)) = schema.values(py, &dict) else {
                return Ok(None);
            };
            if locs.iter().flatten().any(|v| !coordinate(v)) {
                return Ok(None);
            }

            let mut pushed_children = Vec::<ContainerWork<'py>>::new();
            if schema_idx == self.module_idx {
                if !self.preflight_other_container_fields(
                    py,
                    plan,
                    schema,
                    &fields,
                    &["body"],
                    depth,
                    &mut total_visits,
                )? {
                    return Ok(None);
                }
                self.preflight_stmt_list(
                    py,
                    plan,
                    &dict,
                    StmtField::Body,
                    field_by_name(schema, &fields, "body"),
                    Some((pos, import_lineno.clone())),
                    depth + 1,
                    is_920,
                    &mut total_visits,
                    &mut seen_named_exprs,
                    &mut pushed_children,
                    &mut ops,
                )?;
            } else if schema_idx == self.func_def_idx
                || schema_idx == self.async_func_def_idx
                || schema_idx == self.class_def_idx
                || schema_idx == self.with_idx
                || schema_idx == self.async_with_idx
                || schema_idx == self.match_case_idx
                || schema_idx == self.except_handler_idx
            {
                if !self.preflight_other_container_fields(
                    py,
                    plan,
                    schema,
                    &fields,
                    &["body"],
                    depth,
                    &mut total_visits,
                )? {
                    return Ok(None);
                }
                self.preflight_stmt_list(
                    py,
                    plan,
                    &dict,
                    StmtField::Body,
                    field_by_name(schema, &fields, "body"),
                    None,
                    depth + 1,
                    is_920,
                    &mut total_visits,
                    &mut seen_named_exprs,
                    &mut pushed_children,
                    &mut ops,
                )?;
            } else if schema_idx == self.for_idx
                || schema_idx == self.async_for_idx
                || schema_idx == self.while_idx
                || schema_idx == self.if_idx
            {
                if !self.preflight_other_container_fields(
                    py,
                    plan,
                    schema,
                    &fields,
                    &["body", "orelse"],
                    depth,
                    &mut total_visits,
                )? {
                    return Ok(None);
                }
                self.preflight_stmt_list(
                    py,
                    plan,
                    &dict,
                    StmtField::Body,
                    field_by_name(schema, &fields, "body"),
                    None,
                    depth + 1,
                    is_920,
                    &mut total_visits,
                    &mut seen_named_exprs,
                    &mut pushed_children,
                    &mut ops,
                )?;
                self.preflight_stmt_list(
                    py,
                    plan,
                    &dict,
                    StmtField::Orelse,
                    field_by_name(schema, &fields, "orelse"),
                    None,
                    depth + 1,
                    is_920,
                    &mut total_visits,
                    &mut seen_named_exprs,
                    &mut pushed_children,
                    &mut ops,
                )?;
            } else if schema_idx == self.match_idx {
                if !self.preflight_other_container_fields(
                    py,
                    plan,
                    schema,
                    &fields,
                    &["cases"],
                    depth,
                    &mut total_visits,
                )? {
                    return Ok(None);
                }
                let Some(cases_any) = field_by_name(schema, &fields, "cases") else {
                    return Ok(None);
                };
                if !cases_any.is_exact_instance_of::<PyList>() {
                    return Ok(None);
                }
                for case_item in cases_any.cast::<PyList>()?.iter() {
                    if plan.indices.get(&(case_item.get_type_ptr() as usize))
                        != Some(&self.match_case_idx)
                    {
                        return Ok(None);
                    }
                    pushed_children.push(ContainerWork::Node(
                        case_item,
                        self.match_case_idx,
                        depth + 1,
                    ));
                }
            } else if schema_idx == self.try_idx || schema_idx == self.try_star_idx {
                if !self.preflight_other_container_fields(
                    py,
                    plan,
                    schema,
                    &fields,
                    &["body", "handlers", "orelse", "finalbody"],
                    depth,
                    &mut total_visits,
                )? {
                    return Ok(None);
                }
                self.preflight_stmt_list(
                    py,
                    plan,
                    &dict,
                    StmtField::Body,
                    field_by_name(schema, &fields, "body"),
                    None,
                    depth + 1,
                    is_920,
                    &mut total_visits,
                    &mut seen_named_exprs,
                    &mut pushed_children,
                    &mut ops,
                )?;
                let Some(handlers_any) = field_by_name(schema, &fields, "handlers") else {
                    return Ok(None);
                };
                if !handlers_any.is_exact_instance_of::<PyList>() {
                    return Ok(None);
                }
                for h_item in handlers_any.cast::<PyList>()?.iter() {
                    if plan.indices.get(&(h_item.get_type_ptr() as usize))
                        != Some(&self.except_handler_idx)
                    {
                        return Ok(None);
                    }
                    pushed_children.push(ContainerWork::Node(
                        h_item,
                        self.except_handler_idx,
                        depth + 1,
                    ));
                }
                self.preflight_stmt_list(
                    py,
                    plan,
                    &dict,
                    StmtField::Orelse,
                    field_by_name(schema, &fields, "orelse"),
                    None,
                    depth + 1,
                    is_920,
                    &mut total_visits,
                    &mut seen_named_exprs,
                    &mut pushed_children,
                    &mut ops,
                )?;
                self.preflight_stmt_list(
                    py,
                    plan,
                    &dict,
                    StmtField::Finalbody,
                    field_by_name(schema, &fields, "finalbody"),
                    None,
                    depth + 1,
                    is_920,
                    &mut total_visits,
                    &mut seen_named_exprs,
                    &mut pushed_children,
                    &mut ops,
                )?;
            }

            if total_visits == usize::MAX {
                return Ok(None);
            }
            stack.extend(pushed_children);
        }

        // Phase 2: Allocate fresh per-module markers and execute validated rewrite plan.
        let markers = self.alloc_markers(py, plan)?;
        let mut assert_count = 0usize;
        let mut scope_stack: Vec<HashMap<String, ExprNode<'py>>> = if is_920 {
            Vec::new()
        } else {
            vec![HashMap::new()]
        };

        for op in ops {
            match op {
                PlanOp::PushScope => scope_stack.push(HashMap::new()),
                PlanOp::PopScope => {
                    scope_stack.pop();
                }
                PlanOp::RewriteList {
                    owner_dict,
                    field,
                    items,
                    insert_imports,
                } => {
                    let mut out = Vec::with_capacity(items.len() + 4);
                    let mut imports = if let Some((at, ref lineno)) = insert_imports {
                        let imp1 = self.make_import(
                            py,
                            plan,
                            &self.consts.builtins,
                            &self.consts.py_builtins,
                            lineno,
                        )?;
                        let imp2 = self.make_import(
                            py,
                            plan,
                            &self.consts.pytest_rewrite,
                            &self.consts.pytest_ar,
                            lineno,
                        )?;
                        Some((at, imp1, imp2))
                    } else {
                        None
                    };

                    for (idx, item) in items.into_iter().enumerate() {
                        if imports.as_ref().is_some_and(|(at, _, _)| *at == idx) {
                            let (_, imp1, imp2) = imports.take().unwrap();
                            out.push(imp1);
                            out.push(imp2);
                        }
                        match item {
                            StmtItem::Keep(stmt) => out.push(stmt),
                            StmtItem::Assert(assert_ir) => {
                                assert_count += 1;
                                self.rewrite_assert(
                                    py,
                                    plan,
                                    &markers,
                                    *assert_ir,
                                    is_920,
                                    &mut scope_stack,
                                    &mut out,
                                )?;
                            }
                        }
                    }
                    if let Some((_, imp1, imp2)) = imports {
                        out.push(imp1);
                        out.push(imp2);
                    }

                    let new_list = PyList::new(py, &out)?;
                    set_attr(&owner_dict, self.keys.stmt_field(field), new_list.as_ptr())?;
                }
            }
        }

        Ok(Some(assert_count))
    }

    #[allow(clippy::too_many_arguments)]
    fn preflight_other_container_fields<'py>(
        &self,
        py: Python<'py>,
        plan: &LocationPlan,
        schema: &Schema,
        fields: &[Option<Bound<'py, PyAny>>],
        handled: &[&str],
        depth: usize,
        total_visits: &mut usize,
    ) -> PyResult<bool> {
        for (name, &idx) in &schema.field_indices {
            if handled.contains(&name.as_str()) {
                continue;
            }
            if let Some(Some(val)) = fields.get(idx) {
                if !self.preflight_retained_value(py, plan, val, depth + 1, total_visits)? {
                    return Ok(false);
                }
            }
        }
        Ok(true)
    }

    fn preflight_retained_value<'py>(
        &self,
        py: Python<'py>,
        plan: &LocationPlan,
        value: &Bound<'py, PyAny>,
        depth: usize,
        total_visits: &mut usize,
    ) -> PyResult<bool> {
        if plan.indices.contains_key(&(value.get_type_ptr() as usize)) {
            return self.preflight_retained_subtree(py, plan, value, depth, total_visits);
        }
        if value.is_exact_instance_of::<PyList>() {
            for item in value.cast::<PyList>()?.iter() {
                if plan.indices.contains_key(&(item.get_type_ptr() as usize)) {
                    if !self.preflight_retained_subtree(py, plan, &item, depth, total_visits)? {
                        return Ok(false);
                    }
                } else if !plan.scalars.contains(&(item.get_type_ptr() as usize)) {
                    return Ok(false);
                }
            }
            return Ok(true);
        }
        Ok(plan.scalars.contains(&(value.get_type_ptr() as usize)))
    }

    fn preflight_retained_subtree<'py>(
        &self,
        py: Python<'py>,
        plan: &LocationPlan,
        root: &Bound<'py, PyAny>,
        start_depth: usize,
        total_visits: &mut usize,
    ) -> PyResult<bool> {
        let mut stack = vec![RetainedWork::Visit(root.clone(), start_depth)];
        let mut active = HashSet::new();
        while let Some(work) = stack.pop() {
            let (node, depth) = match work {
                RetainedWork::Exit(ptr) => {
                    active.remove(&ptr);
                    continue;
                }
                RetainedWork::Visit(node, depth) => (node, depth),
            };
            *total_visits = total_visits.saturating_add(1);
            let ptr = node.as_ptr() as usize;
            if depth > MAX_DEPTH || *total_visits > MAX_BATCH_VISITS || !active.insert(ptr) {
                return Ok(false);
            }
            let Some(&idx) = plan.indices.get(&(node.get_type_ptr() as usize)) else {
                return Ok(false);
            };
            if idx == self.assert_idx {
                return Ok(false);
            }
            let schema = &plan.schemas[idx];
            let Some(dict) = dictionary(py, &node)? else {
                return Ok(false);
            };
            if schema.fields.is_empty() && !schema.attributes.iter().any(|present| *present) {
                if !dict.is_empty() {
                    return Ok(false);
                }
                active.remove(&ptr);
                continue;
            }
            let Some((fields, locs)) = schema.values(py, &dict) else {
                return Ok(false);
            };
            if locs.iter().flatten().any(|v| !coordinate(v)) {
                return Ok(false);
            }
            let mut children = Vec::new();
            for val in fields.into_iter().flatten() {
                if plan.indices.contains_key(&(val.get_type_ptr() as usize)) {
                    children.push(val);
                } else if val.is_exact_instance_of::<PyList>() {
                    for item in val.cast::<PyList>()?.iter() {
                        if plan.indices.contains_key(&(item.get_type_ptr() as usize)) {
                            children.push(item);
                        } else if !plan.scalars.contains(&(item.get_type_ptr() as usize)) {
                            return Ok(false);
                        }
                    }
                } else if !plan.scalars.contains(&(val.get_type_ptr() as usize)) {
                    return Ok(false);
                }
            }
            stack.push(RetainedWork::Exit(ptr));
            stack.extend(
                children
                    .into_iter()
                    .rev()
                    .map(|child| RetainedWork::Visit(child, depth + 1)),
            );
        }
        Ok(true)
    }

    #[allow(clippy::too_many_arguments)]
    fn preflight_stmt_list<'py>(
        &self,
        py: Python<'py>,
        plan: &LocationPlan,
        owner_dict: &Bound<'py, PyDict>,
        field: StmtField,
        list_any: Option<&Bound<'py, PyAny>>,
        insert_imports: Option<(usize, Bound<'py, PyInt>)>,
        depth: usize,
        is_920: bool,
        total_visits: &mut usize,
        seen_named_exprs: &mut HashSet<usize>,
        pushed_children: &mut Vec<ContainerWork<'py>>,
        ops: &mut Vec<PlanOp<'py>>,
    ) -> PyResult<()> {
        if *total_visits == usize::MAX {
            return Ok(());
        }
        if depth > MAX_DEPTH {
            *total_visits = usize::MAX;
            return Ok(());
        }
        let Some(list_any) = list_any else {
            *total_visits = usize::MAX;
            return Ok(());
        };
        if !list_any.is_exact_instance_of::<PyList>() {
            *total_visits = usize::MAX;
            return Ok(());
        }
        let list = list_any.cast::<PyList>()?;
        let mut has_assert = false;
        let mut items = Vec::with_capacity(list.len());
        for child in list.iter() {
            *total_visits = total_visits.saturating_add(1);
            if *total_visits > MAX_BATCH_VISITS {
                *total_visits = usize::MAX;
                return Ok(());
            }
            let Some(&child_idx) = plan.indices.get(&(child.get_type_ptr() as usize)) else {
                *total_visits = usize::MAX;
                return Ok(());
            };
            if child_idx == self.assert_idx {
                let Some(assert_ir) = self.preflight_assert(
                    py,
                    plan,
                    &child,
                    depth,
                    is_920,
                    total_visits,
                    seen_named_exprs,
                )?
                else {
                    *total_visits = usize::MAX;
                    return Ok(());
                };
                has_assert = true;
                items.push(StmtItem::Assert(Box::new(assert_ir)));
            } else {
                if self.is_stmt_container(child_idx) {
                    pushed_children.push(ContainerWork::Node(child.clone(), child_idx, depth));
                } else if !self.preflight_retained_subtree(py, plan, &child, depth, total_visits)? {
                    *total_visits = usize::MAX;
                    return Ok(());
                }
                items.push(StmtItem::Keep(child));
            }
        }
        if has_assert || insert_imports.is_some() {
            ops.push(PlanOp::RewriteList {
                owner_dict: owner_dict.clone(),
                field,
                items,
                insert_imports,
            });
        }
        Ok(())
    }

    #[allow(clippy::too_many_arguments)]
    fn preflight_assert<'py>(
        &self,
        py: Python<'py>,
        plan: &LocationPlan,
        assert_obj: &Bound<'py, PyAny>,
        depth: usize,
        is_920: bool,
        total_visits: &mut usize,
        seen_named_exprs: &mut HashSet<usize>,
    ) -> PyResult<Option<AssertIr<'py>>> {
        let Some(dict) = dictionary(py, assert_obj)? else {
            return Ok(None);
        };
        let schema = &plan.schemas[self.assert_idx];
        let Some((fields, locs)) = schema.values(py, &dict) else {
            return Ok(None);
        };
        let Some(loc) = extract_loc(&locs) else {
            return Ok(None);
        };
        let Some(test_any) = field_by_name(schema, &fields, "test") else {
            return Ok(None);
        };
        // Non-empty tuple assertions emit PytestAssertRewriteWarning on stock.
        if plan.indices.get(&(test_any.get_type_ptr() as usize)) == Some(&self.tuple_idx) {
            let Some(t_dict) = dictionary(py, test_any)? else {
                return Ok(None);
            };
            let t_schema = &plan.schemas[self.tuple_idx];
            let Some((t_fields, _)) = t_schema.values(py, &t_dict) else {
                return Ok(None);
            };
            let Some(elts) = field_by_name(t_schema, &t_fields, "elts") else {
                return Ok(None);
            };
            if !elts.is_exact_instance_of::<PyList>() || !elts.cast::<PyList>()?.is_empty() {
                return Ok(None);
            }
        }

        let mut active = HashSet::new();
        let Some(test) = self.preflight_expr(
            py,
            plan,
            test_any,
            depth + 1,
            is_920,
            total_visits,
            &mut active,
            seen_named_exprs,
        )?
        else {
            return Ok(None);
        };

        let msg = match field_by_name(schema, &fields, "msg") {
            Some(msg_any) if !msg_any.is_none() => {
                let mut msg_walrus = Vec::new();
                if !self.preflight_generic_subtree(
                    py,
                    plan,
                    msg_any,
                    depth + 1,
                    is_920,
                    total_visits,
                    &mut active,
                    seen_named_exprs,
                    &mut msg_walrus,
                )? {
                    return Ok(None);
                }
                Some(msg_any.clone())
            }
            _ => None,
        };

        Ok(Some(AssertIr { loc, test, msg }))
    }

    #[allow(clippy::too_many_arguments)]
    fn preflight_expr<'py>(
        &self,
        py: Python<'py>,
        plan: &LocationPlan,
        node: &Bound<'py, PyAny>,
        depth: usize,
        is_920: bool,
        total_visits: &mut usize,
        active: &mut HashSet<usize>,
        seen_named_exprs: &mut HashSet<usize>,
    ) -> PyResult<Option<ExprNode<'py>>> {
        *total_visits = total_visits.saturating_add(1);
        let ptr = node.as_ptr() as usize;
        if depth > MAX_DEPTH || *total_visits > MAX_BATCH_VISITS || !active.insert(ptr) {
            return Ok(None);
        }
        let result = self.preflight_expr_inner(
            py,
            plan,
            node,
            depth,
            is_920,
            total_visits,
            active,
            seen_named_exprs,
        );
        active.remove(&ptr);
        result
    }

    #[allow(clippy::too_many_arguments)]
    fn preflight_expr_inner<'py>(
        &self,
        py: Python<'py>,
        plan: &LocationPlan,
        node: &Bound<'py, PyAny>,
        depth: usize,
        is_920: bool,
        total_visits: &mut usize,
        active: &mut HashSet<usize>,
        seen_named_exprs: &mut HashSet<usize>,
    ) -> PyResult<Option<ExprNode<'py>>> {
        let Some(&idx) = plan.indices.get(&(node.get_type_ptr() as usize)) else {
            return Ok(None);
        };
        if idx == self.assert_idx {
            return Ok(None);
        }
        let schema = &plan.schemas[idx];
        let Some(dict) = dictionary(py, node)? else {
            return Ok(None);
        };
        let Some((fields, locs)) = schema.values(py, &dict) else {
            return Ok(None);
        };
        let Some(loc) = extract_loc(&locs) else {
            return Ok(None);
        };

        let mut walrus_targets = Vec::new();

        if idx == self.name_idx {
            let Some(id_any) = field_by_name(schema, &fields, "id") else {
                return Ok(None);
            };
            let Some(ctx_any) = field_by_name(schema, &fields, "ctx") else {
                return Ok(None);
            };
            if !id_any.is_exact_instance_of::<PyString>()
                || !plan
                    .indices
                    .contains_key(&(ctx_any.get_type_ptr() as usize))
            {
                return Ok(None);
            }
            let Some(ctx_dict) = dictionary(py, ctx_any)? else {
                return Ok(None);
            };
            if !ctx_dict.is_empty() {
                return Ok(None);
            }
            let id_py = id_any.cast::<PyString>()?.clone();
            let Ok(id_str) = id_py.to_str() else {
                return Ok(None);
            };
            return Ok(Some(ExprNode {
                raw: node.clone(),
                schema_idx: idx,
                loc,
                walrus_targets,
                kind: ExprKind::Name {
                    id: id_str.to_owned(),
                    id_py,
                },
            }));
        }

        if idx == self.named_expr_idx {
            let Some(target_any) = field_by_name(schema, &fields, "target") else {
                return Ok(None);
            };
            let Some(val_any) = field_by_name(schema, &fields, "value") else {
                return Ok(None);
            };
            if plan.indices.get(&(target_any.get_type_ptr() as usize)) != Some(&self.name_idx) {
                return Ok(None);
            }
            let Some(target_dict) = dictionary(py, target_any)? else {
                return Ok(None);
            };
            if !is_920
                && (!seen_named_exprs.insert(node.as_ptr() as usize)
                    || !seen_named_exprs.insert(target_any.as_ptr() as usize)
                    || !seen_named_exprs.insert(target_dict.as_ptr() as usize))
            {
                return Ok(None);
            }
            let name_schema = &plan.schemas[self.name_idx];
            let Some((t_fields, t_locs)) = name_schema.values(py, &target_dict) else {
                return Ok(None);
            };
            if extract_loc(&t_locs).is_none() {
                return Ok(None);
            }
            let Some(t_id_any) = field_by_name(name_schema, &t_fields, "id") else {
                return Ok(None);
            };
            let Some(t_ctx_any) = field_by_name(name_schema, &t_fields, "ctx") else {
                return Ok(None);
            };
            if !t_id_any.is_exact_instance_of::<PyString>()
                || !plan
                    .indices
                    .contains_key(&(t_ctx_any.get_type_ptr() as usize))
            {
                return Ok(None);
            }
            let Some(t_ctx_dict) = dictionary(py, t_ctx_any)? else {
                return Ok(None);
            };
            if !t_ctx_dict.is_empty() {
                return Ok(None);
            }
            let target_id_py = t_id_any.cast::<PyString>()?.clone();
            let Ok(target_id_str) = target_id_py.to_str() else {
                return Ok(None);
            };
            let target_id = target_id_str.to_owned();
            walrus_targets.push(target_id.clone());
            if !self.preflight_generic_subtree(
                py,
                plan,
                val_any,
                depth + 1,
                is_920,
                total_visits,
                active,
                seen_named_exprs,
                &mut walrus_targets,
            )? {
                return Ok(None);
            }
            return Ok(Some(ExprNode {
                raw: node.clone(),
                schema_idx: idx,
                loc,
                walrus_targets,
                kind: ExprKind::NamedExpr {
                    target_dict,
                    target_id,
                    target_id_py,
                },
            }));
        }

        if idx == self.bool_op_idx {
            let Some(op_any) = field_by_name(schema, &fields, "op") else {
                return Ok(None);
            };
            let Some(&op_idx) = plan.indices.get(&(op_any.get_type_ptr() as usize)) else {
                return Ok(None);
            };
            if op_idx != self.and_idx && op_idx != self.or_idx {
                return Ok(None);
            }
            let Some(op_dict) = dictionary(py, op_any)? else {
                return Ok(None);
            };
            if !op_dict.is_empty() {
                return Ok(None);
            }
            let Some(vals_any) = field_by_name(schema, &fields, "values") else {
                return Ok(None);
            };
            if !vals_any.is_exact_instance_of::<PyList>() {
                return Ok(None);
            }
            let vals_list = vals_any.cast::<PyList>()?;
            if vals_list.is_empty() {
                return Ok(None);
            }
            let mut values = Vec::with_capacity(vals_list.len());
            for item in vals_list.iter() {
                let Some(child) = self.preflight_expr(
                    py,
                    plan,
                    &item,
                    depth + 1,
                    is_920,
                    total_visits,
                    active,
                    seen_named_exprs,
                )?
                else {
                    return Ok(None);
                };
                walrus_targets.extend(child.walrus_targets.iter().cloned());
                values.push(child);
            }
            return Ok(Some(ExprNode {
                raw: node.clone(),
                schema_idx: idx,
                loc,
                walrus_targets,
                kind: ExprKind::BoolOp {
                    is_or: op_idx == self.or_idx,
                    values,
                },
            }));
        }

        if idx == self.unary_op_idx {
            let Some(op_any) = field_by_name(schema, &fields, "op") else {
                return Ok(None);
            };
            let Some(&op_idx) = plan.indices.get(&(op_any.get_type_ptr() as usize)) else {
                return Ok(None);
            };
            let Some(prefix) = self.unary_ops.get(op_idx).copied().flatten() else {
                return Ok(None);
            };
            let Some(op_dict) = dictionary(py, op_any)? else {
                return Ok(None);
            };
            if !op_dict.is_empty() {
                return Ok(None);
            }
            let Some(operand_any) = field_by_name(schema, &fields, "operand") else {
                return Ok(None);
            };
            let Some(operand) = self.preflight_expr(
                py,
                plan,
                operand_any,
                depth + 1,
                is_920,
                total_visits,
                active,
                seen_named_exprs,
            )?
            else {
                return Ok(None);
            };
            walrus_targets.extend(operand.walrus_targets.iter().cloned());
            return Ok(Some(ExprNode {
                raw: node.clone(),
                schema_idx: idx,
                loc,
                walrus_targets,
                kind: ExprKind::UnaryOp {
                    op: op_any.clone(),
                    prefix,
                    operand: Box::new(operand),
                },
            }));
        }

        if idx == self.bin_op_idx {
            let Some(op_any) = field_by_name(schema, &fields, "op") else {
                return Ok(None);
            };
            let Some(&op_idx) = plan.indices.get(&(op_any.get_type_ptr() as usize)) else {
                return Ok(None);
            };
            let Some(symbol) = self.bin_ops.get(op_idx).copied().flatten() else {
                return Ok(None);
            };
            let Some(op_dict) = dictionary(py, op_any)? else {
                return Ok(None);
            };
            if !op_dict.is_empty() {
                return Ok(None);
            }
            let Some(left_any) = field_by_name(schema, &fields, "left") else {
                return Ok(None);
            };
            let Some(right_any) = field_by_name(schema, &fields, "right") else {
                return Ok(None);
            };
            let Some(left) = self.preflight_expr(
                py,
                plan,
                left_any,
                depth + 1,
                is_920,
                total_visits,
                active,
                seen_named_exprs,
            )?
            else {
                return Ok(None);
            };
            let Some(right) = self.preflight_expr(
                py,
                plan,
                right_any,
                depth + 1,
                is_920,
                total_visits,
                active,
                seen_named_exprs,
            )?
            else {
                return Ok(None);
            };
            walrus_targets.extend(left.walrus_targets.iter().cloned());
            walrus_targets.extend(right.walrus_targets.iter().cloned());
            return Ok(Some(ExprNode {
                raw: node.clone(),
                schema_idx: idx,
                loc,
                walrus_targets,
                kind: ExprKind::BinOp {
                    left: Box::new(left),
                    op: op_any.clone(),
                    symbol,
                    right: Box::new(right),
                },
            }));
        }

        if idx == self.call_idx {
            let Some(func_any) = field_by_name(schema, &fields, "func") else {
                return Ok(None);
            };
            let Some(args_any) = field_by_name(schema, &fields, "args") else {
                return Ok(None);
            };
            let Some(kws_any) = field_by_name(schema, &fields, "keywords") else {
                return Ok(None);
            };
            if !args_any.is_exact_instance_of::<PyList>()
                || !kws_any.is_exact_instance_of::<PyList>()
            {
                return Ok(None);
            }
            let Some(func) = self.preflight_expr(
                py,
                plan,
                func_any,
                depth + 1,
                is_920,
                total_visits,
                active,
                seen_named_exprs,
            )?
            else {
                return Ok(None);
            };
            walrus_targets.extend(func.walrus_targets.iter().cloned());
            let args_list = args_any.cast::<PyList>()?;
            let mut args = Vec::with_capacity(args_list.len());
            for item in args_list.iter() {
                let Some(arg_node) = self.preflight_expr(
                    py,
                    plan,
                    &item,
                    depth + 1,
                    is_920,
                    total_visits,
                    active,
                    seen_named_exprs,
                )?
                else {
                    return Ok(None);
                };
                walrus_targets.extend(arg_node.walrus_targets.iter().cloned());
                args.push(arg_node);
            }
            let kws_list = kws_any.cast::<PyList>()?;
            let mut keywords = Vec::with_capacity(kws_list.len());
            let kw_schema = &plan.schemas[self.keyword_idx];
            for kw_item in kws_list.iter() {
                let kw_ptr = kw_item.as_ptr() as usize;
                if plan.indices.get(&(kw_item.get_type_ptr() as usize)) != Some(&self.keyword_idx)
                    || !active.insert(kw_ptr)
                {
                    return Ok(None);
                }
                let Some(kw_dict) = dictionary(py, &kw_item)? else {
                    active.remove(&kw_ptr);
                    return Ok(None);
                };
                let Some((kw_fields, kw_locs)) = kw_schema.values(py, &kw_dict) else {
                    active.remove(&kw_ptr);
                    return Ok(None);
                };
                if extract_loc(&kw_locs).is_none() {
                    active.remove(&kw_ptr);
                    return Ok(None);
                }
                let Some(kw_arg_any) = field_by_name(kw_schema, &kw_fields, "arg") else {
                    active.remove(&kw_ptr);
                    return Ok(None);
                };
                let arg = if kw_arg_any.is_none() {
                    None
                } else if kw_arg_any.is_exact_instance_of::<PyString>() {
                    let arg_py = kw_arg_any.cast::<PyString>()?.clone();
                    let Ok(arg_s) = arg_py.to_str() else {
                        active.remove(&kw_ptr);
                        return Ok(None);
                    };
                    Some((arg_s.to_owned(), arg_py))
                } else {
                    active.remove(&kw_ptr);
                    return Ok(None);
                };
                let Some(kw_val_any) = field_by_name(kw_schema, &kw_fields, "value") else {
                    active.remove(&kw_ptr);
                    return Ok(None);
                };
                let val_res = self.preflight_expr(
                    py,
                    plan,
                    kw_val_any,
                    depth + 1,
                    is_920,
                    total_visits,
                    active,
                    seen_named_exprs,
                )?;
                active.remove(&kw_ptr);
                let Some(value) = val_res else {
                    return Ok(None);
                };
                walrus_targets.extend(value.walrus_targets.iter().cloned());
                keywords.push(CallKeyword {
                    kw_dict,
                    arg,
                    value,
                });
            }
            return Ok(Some(ExprNode {
                raw: node.clone(),
                schema_idx: idx,
                loc,
                walrus_targets,
                kind: ExprKind::Call {
                    func: Box::new(func),
                    args,
                    keywords,
                },
            }));
        }

        if idx == self.starred_idx {
            let Some(val_any) = field_by_name(schema, &fields, "value") else {
                return Ok(None);
            };
            let Some(ctx_any) = field_by_name(schema, &fields, "ctx") else {
                return Ok(None);
            };
            if !plan
                .indices
                .contains_key(&(ctx_any.get_type_ptr() as usize))
            {
                return Ok(None);
            }
            let Some(ctx_dict) = dictionary(py, ctx_any)? else {
                return Ok(None);
            };
            if !ctx_dict.is_empty() {
                return Ok(None);
            }
            let Some(value) = self.preflight_expr(
                py,
                plan,
                val_any,
                depth + 1,
                is_920,
                total_visits,
                active,
                seen_named_exprs,
            )?
            else {
                return Ok(None);
            };
            walrus_targets.extend(value.walrus_targets.iter().cloned());
            return Ok(Some(ExprNode {
                raw: node.clone(),
                schema_idx: idx,
                loc,
                walrus_targets,
                kind: ExprKind::Starred {
                    value: Box::new(value),
                    ctx: ctx_any.clone(),
                },
            }));
        }

        if idx == self.attribute_idx {
            let Some(val_any) = field_by_name(schema, &fields, "value") else {
                return Ok(None);
            };
            let Some(attr_any) = field_by_name(schema, &fields, "attr") else {
                return Ok(None);
            };
            let Some(ctx_any) = field_by_name(schema, &fields, "ctx") else {
                return Ok(None);
            };
            let Some(&ctx_idx) = plan.indices.get(&(ctx_any.get_type_ptr() as usize)) else {
                return Ok(None);
            };
            let Some(ctx_dict) = dictionary(py, ctx_any)? else {
                return Ok(None);
            };
            if !ctx_dict.is_empty() || !attr_any.is_exact_instance_of::<PyString>() {
                return Ok(None);
            }
            if ctx_idx == self.load_idx {
                let attr_py = attr_any.cast::<PyString>()?.clone();
                let Ok(attr_s) = attr_py.to_str() else {
                    return Ok(None);
                };
                let Some(value) = self.preflight_expr(
                    py,
                    plan,
                    val_any,
                    depth + 1,
                    is_920,
                    total_visits,
                    active,
                    seen_named_exprs,
                )?
                else {
                    return Ok(None);
                };
                walrus_targets.extend(value.walrus_targets.iter().cloned());
                return Ok(Some(ExprNode {
                    raw: node.clone(),
                    schema_idx: idx,
                    loc,
                    walrus_targets,
                    kind: ExprKind::AttributeLoad {
                        value: Box::new(value),
                        attr: attr_s.to_owned(),
                        attr_py,
                    },
                }));
            }
        }

        if idx == self.compare_idx {
            let Some(left_any) = field_by_name(schema, &fields, "left") else {
                return Ok(None);
            };
            let Some(ops_any) = field_by_name(schema, &fields, "ops") else {
                return Ok(None);
            };
            let Some(comps_any) = field_by_name(schema, &fields, "comparators") else {
                return Ok(None);
            };
            if !ops_any.is_exact_instance_of::<PyList>()
                || !comps_any.is_exact_instance_of::<PyList>()
            {
                return Ok(None);
            }
            let ops_list = ops_any.cast::<PyList>()?;
            let comps_list = comps_any.cast::<PyList>()?;
            if ops_list.is_empty() || ops_list.len() != comps_list.len() {
                return Ok(None);
            }
            let Some(left) = self.preflight_expr(
                py,
                plan,
                left_any,
                depth + 1,
                is_920,
                total_visits,
                active,
                seen_named_exprs,
            )?
            else {
                return Ok(None);
            };
            walrus_targets.extend(left.walrus_targets.iter().cloned());
            let mut ops = Vec::with_capacity(ops_list.len());
            for op_item in ops_list.iter() {
                let Some(&op_idx) = plan.indices.get(&(op_item.get_type_ptr() as usize)) else {
                    return Ok(None);
                };
                let Some(sym) = self.bin_ops.get(op_idx).copied().flatten() else {
                    return Ok(None);
                };
                let Some(op_dict) = dictionary(py, &op_item)? else {
                    return Ok(None);
                };
                if !op_dict.is_empty() {
                    return Ok(None);
                }
                ops.push((op_item, sym));
            }
            let mut comparators = Vec::with_capacity(comps_list.len());
            for comp_item in comps_list.iter() {
                let Some(comp_node) = self.preflight_expr(
                    py,
                    plan,
                    &comp_item,
                    depth + 1,
                    is_920,
                    total_visits,
                    active,
                    seen_named_exprs,
                )?
                else {
                    return Ok(None);
                };
                walrus_targets.extend(comp_node.walrus_targets.iter().cloned());
                comparators.push(comp_node);
            }
            return Ok(Some(ExprNode {
                raw: node.clone(),
                schema_idx: idx,
                loc,
                walrus_targets,
                kind: ExprKind::Compare {
                    comp_dict: dict,
                    left: Box::new(left),
                    ops,
                    comparators,
                },
            }));
        }

        // Generic expression: validate all descendants and collect nested walrus targets.
        for field_val in fields.into_iter().flatten() {
            if !self.preflight_field_value(
                py,
                plan,
                &field_val,
                depth + 1,
                is_920,
                total_visits,
                active,
                seen_named_exprs,
                &mut walrus_targets,
            )? {
                return Ok(None);
            }
        }
        Ok(Some(ExprNode {
            raw: node.clone(),
            schema_idx: idx,
            loc,
            walrus_targets,
            kind: ExprKind::Other,
        }))
    }

    #[allow(clippy::too_many_arguments)]
    fn preflight_field_value<'py>(
        &self,
        py: Python<'py>,
        plan: &LocationPlan,
        value: &Bound<'py, PyAny>,
        depth: usize,
        is_920: bool,
        total_visits: &mut usize,
        active: &mut HashSet<usize>,
        seen_named_exprs: &mut HashSet<usize>,
        walrus_targets: &mut Vec<String>,
    ) -> PyResult<bool> {
        if plan.indices.contains_key(&(value.get_type_ptr() as usize)) {
            return self.preflight_generic_subtree(
                py,
                plan,
                value,
                depth,
                is_920,
                total_visits,
                active,
                seen_named_exprs,
                walrus_targets,
            );
        }
        if value.is_exact_instance_of::<PyList>() {
            for item in value.cast::<PyList>()?.iter() {
                if plan.indices.contains_key(&(item.get_type_ptr() as usize)) {
                    if !self.preflight_generic_subtree(
                        py,
                        plan,
                        &item,
                        depth,
                        is_920,
                        total_visits,
                        active,
                        seen_named_exprs,
                        walrus_targets,
                    )? {
                        return Ok(false);
                    }
                } else if !plan.scalars.contains(&(item.get_type_ptr() as usize)) {
                    return Ok(false);
                }
            }
            return Ok(true);
        }
        Ok(plan.scalars.contains(&(value.get_type_ptr() as usize)))
    }

    #[allow(clippy::too_many_arguments)]
    fn preflight_generic_subtree<'py>(
        &self,
        py: Python<'py>,
        plan: &LocationPlan,
        node: &Bound<'py, PyAny>,
        depth: usize,
        is_920: bool,
        total_visits: &mut usize,
        active: &mut HashSet<usize>,
        seen_named_exprs: &mut HashSet<usize>,
        walrus_targets: &mut Vec<String>,
    ) -> PyResult<bool> {
        *total_visits = total_visits.saturating_add(1);
        let ptr = node.as_ptr() as usize;
        if depth > MAX_DEPTH || *total_visits > MAX_BATCH_VISITS || !active.insert(ptr) {
            return Ok(false);
        }
        let res = self.preflight_generic_inner(
            py,
            plan,
            node,
            depth,
            is_920,
            total_visits,
            active,
            seen_named_exprs,
            walrus_targets,
        );
        active.remove(&ptr);
        res
    }

    #[allow(clippy::too_many_arguments)]
    fn preflight_generic_inner<'py>(
        &self,
        py: Python<'py>,
        plan: &LocationPlan,
        node: &Bound<'py, PyAny>,
        depth: usize,
        is_920: bool,
        total_visits: &mut usize,
        active: &mut HashSet<usize>,
        seen_named_exprs: &mut HashSet<usize>,
        walrus_targets: &mut Vec<String>,
    ) -> PyResult<bool> {
        let Some(&idx) = plan.indices.get(&(node.get_type_ptr() as usize)) else {
            return Ok(false);
        };
        if idx == self.assert_idx {
            return Ok(false);
        }
        let schema = &plan.schemas[idx];
        let Some(dict) = dictionary(py, node)? else {
            return Ok(false);
        };
        if schema.fields.is_empty() && !schema.attributes.iter().any(|present| *present) {
            return Ok(dict.is_empty());
        }
        let Some((fields, locs)) = schema.values(py, &dict) else {
            return Ok(false);
        };
        if schema.attributes == [true, true, true, true] && extract_loc(&locs).is_none() {
            return Ok(false);
        }
        if idx == self.named_expr_idx {
            let Some(target_any) = field_by_name(schema, &fields, "target") else {
                return Ok(false);
            };
            if plan.indices.get(&(target_any.get_type_ptr() as usize)) != Some(&self.name_idx) {
                return Ok(false);
            }
            let Some(t_dict) = dictionary(py, target_any)? else {
                return Ok(false);
            };
            if !is_920
                && (!seen_named_exprs.insert(node.as_ptr() as usize)
                    || !seen_named_exprs.insert(target_any.as_ptr() as usize)
                    || !seen_named_exprs.insert(t_dict.as_ptr() as usize))
            {
                return Ok(false);
            }
            let name_schema = &plan.schemas[self.name_idx];
            let Some((t_fields, _)) = name_schema.values(py, &t_dict) else {
                return Ok(false);
            };
            let Some(t_id_any) = field_by_name(name_schema, &t_fields, "id") else {
                return Ok(false);
            };
            if !t_id_any.is_exact_instance_of::<PyString>() {
                return Ok(false);
            }
            let Ok(t_id) = t_id_any.cast::<PyString>()?.to_str() else {
                return Ok(false);
            };
            walrus_targets.push(t_id.to_owned());
        }
        for field_val in fields.into_iter().flatten() {
            if !self.preflight_field_value(
                py,
                plan,
                &field_val,
                depth + 1,
                is_920,
                total_visits,
                active,
                seen_named_exprs,
                walrus_targets,
            )? {
                return Ok(false);
            }
        }
        Ok(true)
    }

    #[allow(clippy::too_many_arguments)]
    fn rewrite_assert<'py>(
        &self,
        py: Python<'py>,
        plan: &LocationPlan,
        markers: &Markers<'py>,
        assert_ir: AssertIr<'py>,
        is_920: bool,
        scope_stack: &mut [HashMap<String, ExprNode<'py>>],
        out_stmts: &mut Vec<Bound<'py, PyAny>>,
    ) -> PyResult<()> {
        let mut ctx = AssertRewriter {
            py,
            assets: self,
            plan,
            markers,
            assert_loc: assert_ir.loc,
            is_920,
            counter: 0,
            statements: Vec::with_capacity(8),
            expl_stmts: Vec::with_capacity(4),
            variables: Vec::with_capacity(8),
            format_stack: vec![Vec::new()],
        };
        let mut scope_empty = HashMap::new();
        let scope_map = if is_920 {
            &mut scope_empty
        } else {
            scope_stack.last_mut().unwrap()
        };

        let top = ctx.visit(assert_ir.test, scope_map)?;
        let (neg_obj, neg_dict) = self.alloc(py, plan, self.unary_op_idx)?;
        set_attr(&neg_dict, &self.keys.op, markers.op_not.as_ptr())?;
        set_attr(&neg_dict, &self.keys.operand, top.expr.as_ptr())?;
        self.stamp_loc(&neg_dict, &ctx.assert_loc)?;

        let (assertmsg, full_expl) = if let Some(msg_expr) = assert_ir.msg {
            let call = self.make_helper(
                py,
                plan,
                markers,
                &self.consts.format_assertmsg,
                &[msg_expr],
                &ctx.assert_loc,
            )?;
            (call, format!("\n>assert {}", top.expl))
        } else {
            let empty_c =
                self.make_constant(py, plan, self.consts.empty_str.as_ptr(), &ctx.assert_loc)?;
            (empty_c, format!("assert {}", top.expl))
        };

        let expl_const = self.make_constant(
            py,
            plan,
            PyString::new(py, &full_expl).as_ptr(),
            &ctx.assert_loc,
        )?;
        let (tmpl_obj, tmpl_dict) = self.alloc(py, plan, self.bin_op_idx)?;
        set_attr(&tmpl_dict, &self.keys.left, assertmsg.as_ptr())?;
        set_attr(&tmpl_dict, &self.keys.op, markers.op_add.as_ptr())?;
        set_attr(&tmpl_dict, &self.keys.right, expl_const.as_ptr())?;
        self.stamp_loc(&tmpl_dict, &ctx.assert_loc)?;

        let msg_name = ctx.pop_format_context(&tmpl_obj)?;
        let fmt_call = self.make_helper(
            py,
            plan,
            markers,
            &self.consts.format_explanation,
            &[msg_name],
            &ctx.assert_loc,
        )?;
        let err_name = self.make_name_load(
            py,
            plan,
            markers,
            self.consts.assertion_error.as_ptr(),
            &ctx.assert_loc,
        )?;
        let exc_args = PyList::new(py, [fmt_call])?;
        let empty_kws = PyList::empty(py);
        let exc_call = self.make_call(
            py,
            plan,
            err_name.as_ptr(),
            &exc_args,
            &empty_kws,
            &ctx.assert_loc,
        )?;
        let (raise_obj, raise_dict) = self.alloc(py, plan, self.raise_idx)?;
        set_attr(&raise_dict, &self.keys.exc, exc_call.as_ptr())?;
        set_attr(&raise_dict, &self.keys.cause, py.None().as_ptr())?;
        self.stamp_loc(&raise_dict, &ctx.assert_loc)?;
        ctx.expl_stmts.push(raise_obj);

        let body_list = PyList::new(py, &ctx.expl_stmts)?;
        let empty_orelse = PyList::empty(py);
        let (if_obj, if_dict) = self.alloc(py, plan, self.if_idx)?;
        set_attr(&if_dict, &self.keys.test, neg_obj.as_ptr())?;
        set_attr(&if_dict, &self.keys.body, body_list.as_ptr())?;
        set_attr(&if_dict, &self.keys.orelse, empty_orelse.as_ptr())?;
        self.stamp_loc(&if_dict, &ctx.assert_loc)?;
        ctx.statements.push(if_obj);

        if !ctx.variables.is_empty() {
            let mut store_targets = Vec::with_capacity(ctx.variables.len());
            for var_py in &ctx.variables {
                store_targets.push(self.make_name_store(
                    py,
                    plan,
                    markers,
                    var_py.as_ptr(),
                    &ctx.assert_loc,
                )?);
            }
            let targets_list = PyList::new(py, &store_targets)?;
            let none_const = self.make_constant(py, plan, py.None().as_ptr(), &ctx.assert_loc)?;
            let clear_stmt = self.make_assign(
                py,
                plan,
                &targets_list,
                none_const.as_ptr(),
                &ctx.assert_loc,
            )?;
            ctx.statements.push(clear_stmt);
        }

        out_stmts.extend(ctx.statements);
        Ok(())
    }
}

type FormatFrame<'py> = Vec<(Bound<'py, PyString>, Bound<'py, PyAny>)>;

struct AssertRewriter<'a, 'py> {
    py: Python<'py>,
    assets: &'a RewriterAssets,
    plan: &'a LocationPlan,
    markers: &'a Markers<'py>,
    assert_loc: Loc<'py>,
    is_920: bool,
    counter: usize,
    statements: Vec<Bound<'py, PyAny>>,
    expl_stmts: Vec<Bound<'py, PyAny>>,
    variables: Vec<Bound<'py, PyString>>,
    format_stack: Vec<FormatFrame<'py>>,
}

impl<'a, 'py> AssertRewriter<'a, 'py> {
    #[inline]
    fn variable(&mut self) -> (String, Bound<'py, PyString>) {
        let idx = self.counter;
        self.counter += 1;
        let (s, py_str) = if let Some((s, cached)) = self.assets.consts.assert_vars.get(idx) {
            (s.clone(), cached.bind(self.py).clone())
        } else {
            let s = format!("@py_assert{idx}");
            let p = PyString::new(self.py, &s);
            (s, p)
        };
        self.variables.push(py_str.clone());
        (s, py_str)
    }

    #[inline]
    fn assign(
        &mut self,
        expr: &Bound<'py, PyAny>,
        expr_loc: &Loc<'py>,
    ) -> PyResult<(String, Bound<'py, PyAny>)> {
        let (var_str, var_py) = self.variable();
        let store = self.assets.make_name_store(
            self.py,
            self.plan,
            self.markers,
            var_py.as_ptr(),
            &self.assert_loc,
        )?;
        let targets = PyList::new(self.py, [store])?;
        let assign_stmt = self.assets.make_assign(
            self.py,
            self.plan,
            &targets,
            expr.as_ptr(),
            &self.assert_loc,
        )?;
        self.statements.push(assign_stmt);
        let load = self.assets.make_name_load(
            self.py,
            self.plan,
            self.markers,
            var_py.as_ptr(),
            expr_loc,
        )?;
        Ok((var_str, load))
    }

    #[inline]
    fn display(&self, expr: &Bound<'py, PyAny>) -> PyResult<Bound<'py, PyAny>> {
        self.assets.make_helper(
            self.py,
            self.plan,
            self.markers,
            &self.assets.consts.saferepr,
            std::slice::from_ref(expr),
            &self.assert_loc,
        )
    }

    #[inline]
    fn explanation_param(&mut self, expr: Bound<'py, PyAny>) -> String {
        let idx = self.counter;
        self.counter += 1;
        let (placeholder, key_py) = if let Some((fmt, p)) = self.assets.consts.py_keys.get(idx) {
            (fmt.clone(), p.bind(self.py).clone())
        } else {
            let k = format!("py{idx}");
            let fmt = format!("%(py{idx})s");
            let p = PyString::new(self.py, &k);
            (fmt, p)
        };
        self.format_stack.last_mut().unwrap().push((key_py, expr));
        placeholder
    }

    #[inline]
    fn push_format_context(&mut self) {
        self.format_stack.push(Vec::new());
    }

    fn pop_format_context(&mut self, expl_expr: &Bound<'py, PyAny>) -> PyResult<Bound<'py, PyAny>> {
        let current = self.format_stack.pop().unwrap();
        let mut keys_vec = Vec::with_capacity(current.len());
        let mut vals_vec = Vec::with_capacity(current.len());
        for (key_py, val) in current {
            keys_vec.push(self.assets.make_constant(
                self.py,
                self.plan,
                key_py.as_ptr(),
                &self.assert_loc,
            )?);
            vals_vec.push(val);
        }
        let keys_list = PyList::new(self.py, &keys_vec)?;
        let vals_list = PyList::new(self.py, &vals_vec)?;
        let (dict_obj, dict_dict) = self
            .assets
            .alloc(self.py, self.plan, self.assets.dict_idx)?;
        set_attr(&dict_dict, &self.assets.keys.keys, keys_list.as_ptr())?;
        set_attr(&dict_dict, &self.assets.keys.values, vals_list.as_ptr())?;
        self.assets.stamp_loc(&dict_dict, &self.assert_loc)?;

        let (form_obj, form_dict) =
            self.assets
                .alloc(self.py, self.plan, self.assets.bin_op_idx)?;
        set_attr(&form_dict, &self.assets.keys.left, expl_expr.as_ptr())?;
        set_attr(
            &form_dict,
            &self.assets.keys.op,
            self.markers.op_mod.as_ptr(),
        )?;
        set_attr(&form_dict, &self.assets.keys.right, dict_obj.as_ptr())?;
        self.assets.stamp_loc(&form_dict, &self.assert_loc)?;

        let idx = self.counter;
        self.counter += 1;
        let fmt_var = if let Some(cached) = self.assets.consts.format_vars.get(idx) {
            cached.bind(self.py).clone()
        } else {
            PyString::new(self.py, &format!("@py_format{idx}"))
        };
        let store = self.assets.make_name_store(
            self.py,
            self.plan,
            self.markers,
            fmt_var.as_ptr(),
            &self.assert_loc,
        )?;
        let targets = PyList::new(self.py, [store])?;
        let assign_stmt = self.assets.make_assign(
            self.py,
            self.plan,
            &targets,
            form_obj.as_ptr(),
            &self.assert_loc,
        )?;
        self.expl_stmts.push(assign_stmt);
        self.assets.make_name_load(
            self.py,
            self.plan,
            self.markers,
            fmt_var.as_ptr(),
            &self.assert_loc,
        )
    }

    fn visit_operand(
        &mut self,
        operand: ExprNode<'py>,
        later: &[ExprNode<'py>],
        scope_map: &mut HashMap<String, ExprNode<'py>>,
    ) -> PyResult<(VisitOut<'py>, Loc<'py>)> {
        let op_loc = operand.loc.clone();
        if !self.is_920 {
            let out = self.visit(operand, scope_map)?;
            return Ok((out, op_loc));
        }
        let before_len = self.format_stack.last().unwrap().len();
        let mut out = self.visit(operand, scope_map)?;
        let needs_snap = match out.name_id {
            Some(ref id) => walrus_in_later(id, later),
            None => false,
        };
        if needs_snap {
            let (snap_id, snapshot) = self.assign(&out.expr, &op_loc)?;
            let current = self.format_stack.last().unwrap();
            let added_indices: Vec<usize> = (before_len..current.len()).collect();
            for idx in added_indices {
                let disp = self.display(&snapshot)?;
                self.format_stack.last_mut().unwrap()[idx].1 = disp;
            }
            out.expr = snapshot;
            out.name_id = Some(snap_id);
        }
        Ok((out, op_loc))
    }

    fn build_name_explanation(
        &mut self,
        id_py: &Bound<'py, PyString>,
        subject: &Bound<'py, PyAny>,
    ) -> PyResult<String> {
        let locs_attr = self.assets.make_builtin(
            self.py,
            self.plan,
            self.markers,
            &self.assets.consts.locals,
            &self.assert_loc,
        )?;
        let empty = PyList::empty(self.py);
        let locs_call = self.assets.make_call(
            self.py,
            self.plan,
            locs_attr.as_ptr(),
            &empty,
            &empty,
            &self.assert_loc,
        )?;

        let id_const =
            self.assets
                .make_constant(self.py, self.plan, id_py.as_ptr(), &self.assert_loc)?;
        let ops_list = PyList::new(self.py, [&self.markers.op_in])?;
        let comps_list = PyList::new(self.py, [&locs_call])?;
        let (inlocs_obj, inlocs_dict) =
            self.assets
                .alloc(self.py, self.plan, self.assets.compare_idx)?;
        set_attr(&inlocs_dict, &self.assets.keys.left, id_const.as_ptr())?;
        set_attr(&inlocs_dict, &self.assets.keys.ops, ops_list.as_ptr())?;
        set_attr(
            &inlocs_dict,
            &self.assets.keys.comparators,
            comps_list.as_ptr(),
        )?;
        self.assets.stamp_loc(&inlocs_dict, &self.assert_loc)?;

        let dorepr = self.assets.make_helper(
            self.py,
            self.plan,
            self.markers,
            &self.assets.consts.should_repr_global_name,
            std::slice::from_ref(subject),
            &self.assert_loc,
        )?;
        let or_vals = PyList::new(self.py, [&inlocs_obj, &dorepr])?;
        let (test_obj, test_dict) =
            self.assets
                .alloc(self.py, self.plan, self.assets.bool_op_idx)?;
        set_attr(
            &test_dict,
            &self.assets.keys.op,
            self.markers.op_or.as_ptr(),
        )?;
        set_attr(&test_dict, &self.assets.keys.values, or_vals.as_ptr())?;
        self.assets.stamp_loc(&test_dict, &self.assert_loc)?;

        let disp = self.display(subject)?;
        let fallback_const =
            self.assets
                .make_constant(self.py, self.plan, id_py.as_ptr(), &self.assert_loc)?;
        let (ifexp_obj, ifexp_dict) =
            self.assets
                .alloc(self.py, self.plan, self.assets.if_exp_idx)?;
        set_attr(&ifexp_dict, &self.assets.keys.test, test_obj.as_ptr())?;
        set_attr(&ifexp_dict, &self.assets.keys.body, disp.as_ptr())?;
        set_attr(
            &ifexp_dict,
            &self.assets.keys.orelse,
            fallback_const.as_ptr(),
        )?;
        self.assets.stamp_loc(&ifexp_dict, &self.assert_loc)?;

        Ok(self.explanation_param(ifexp_obj))
    }

    fn visit(
        &mut self,
        node: ExprNode<'py>,
        scope_map: &mut HashMap<String, ExprNode<'py>>,
    ) -> PyResult<VisitOut<'py>> {
        let ExprNode { raw, loc, kind, .. } = node;

        match kind {
            ExprKind::Name { id, id_py } => {
                let expl = self.build_name_explanation(&id_py, &raw)?;
                Ok(VisitOut {
                    expr: raw,
                    name_id: Some(id),
                    expl,
                })
            }
            ExprKind::NamedExpr { target_id_py, .. } => {
                let subject = if self.is_920 {
                    self.assets.make_name_load(
                        self.py,
                        self.plan,
                        self.markers,
                        target_id_py.as_ptr(),
                        &self.assert_loc,
                    )?
                } else {
                    raw.clone()
                };
                let expl = self.build_name_explanation(&target_id_py, &subject)?;
                Ok(VisitOut {
                    expr: raw,
                    name_id: None,
                    expl,
                })
            }
            ExprKind::BoolOp { is_or, mut values } => {
                let (res_var_str, res_var_py) = self.variable();
                let empty_elts = PyList::empty(self.py);
                let (list_obj, list_dict) =
                    self.assets
                        .alloc(self.py, self.plan, self.assets.list_idx)?;
                set_attr(&list_dict, &self.assets.keys.elts, empty_elts.as_ptr())?;
                set_attr(
                    &list_dict,
                    &self.assets.keys.ctx,
                    self.markers.ctx_load.as_ptr(),
                )?;
                self.assets.stamp_loc(&list_dict, &self.assert_loc)?;

                let assert_loc = self.assert_loc.clone();
                let (_, expl_list) = self.assign(&list_obj, &assert_loc)?;
                let app = self.assets.make_attribute_load(
                    self.py,
                    self.plan,
                    self.markers,
                    expl_list.as_ptr(),
                    self.assets.consts.append.as_ptr(),
                    &self.assert_loc,
                )?;

                let levels = values.len() - 1;
                self.push_format_context();

                let saved_stmts = std::mem::take(&mut self.statements);
                let saved_expl = std::mem::take(&mut self.expl_stmts);

                let mut level_stmts = Vec::with_capacity(values.len());
                let mut level_expls = Vec::with_capacity(values.len());
                let mut conds = Vec::with_capacity(levels);
                let mut seen_boolop_names: Vec<String> = Vec::new();

                for i in 0..values.len() {
                    if !self.is_920 && i > 0 {
                        if let ExprKind::Compare { left, .. } = &mut values[i].kind {
                            if let ExprKind::NamedExpr {
                                target_dict,
                                target_id,
                                target_id_py,
                            } = &mut left.kind
                            {
                                if seen_boolop_names.iter().any(|prior| prior == target_id) {
                                    let orig_target = target_id.clone();
                                    let (temp_str, temp_py) = self.variable();
                                    set_attr(target_dict, &self.assets.keys.id, temp_py.as_ptr())?;
                                    *target_id = temp_str;
                                    *target_id_py = temp_py;
                                    scope_map.insert(orig_target, (**left).clone());
                                }
                            }
                        }
                    }
                    if !self.is_920 {
                        if let ExprKind::Name { ref id, .. } = values[i].kind {
                            seen_boolop_names.push(id.clone());
                        }
                    }

                    let needs_snapshot = if self.is_920 {
                        match &values[i].kind {
                            ExprKind::NamedExpr { .. } => i < levels,
                            ExprKind::Name { id, .. } => walrus_in_later(id, &values[i + 1..]),
                            _ => false,
                        }
                    } else {
                        false
                    };

                    let v = values[i].clone();
                    self.push_format_context();
                    let v_out = self.visit(v, scope_map)?;

                    let store_res = self.assets.make_name_store(
                        self.py,
                        self.plan,
                        self.markers,
                        res_var_py.as_ptr(),
                        &self.assert_loc,
                    )?;
                    let store_targets = PyList::new(self.py, [store_res])?;
                    let assign_res = self.assets.make_assign(
                        self.py,
                        self.plan,
                        &store_targets,
                        v_out.expr.as_ptr(),
                        &self.assert_loc,
                    )?;
                    self.statements.push(assign_res);

                    let mut cond_base = v_out.expr;
                    if needs_snapshot {
                        let load_res = self.assets.make_name_load(
                            self.py,
                            self.plan,
                            self.markers,
                            res_var_py.as_ptr(),
                            &assert_loc,
                        )?;
                        let (_, snapshot) = self.assign(&load_res, &assert_loc)?;
                        let top_len = self.format_stack.last().unwrap().len();
                        for k_idx in 0..top_len {
                            let disp = self.display(&snapshot)?;
                            self.format_stack.last_mut().unwrap()[k_idx].1 = disp;
                        }
                        cond_base = snapshot;
                    }

                    let expl_str_const = self.assets.make_constant(
                        self.py,
                        self.plan,
                        PyString::new(self.py, &v_out.expl).as_ptr(),
                        &self.assert_loc,
                    )?;
                    let expl_format = self.pop_format_context(&expl_str_const)?;
                    let call_args = PyList::new(self.py, [expl_format])?;
                    let empty_kw = PyList::empty(self.py);
                    let append_call = self.assets.make_call(
                        self.py,
                        self.plan,
                        app.as_ptr(),
                        &call_args,
                        &empty_kw,
                        &self.assert_loc,
                    )?;
                    let (expr_stmt, expr_dict) =
                        self.assets
                            .alloc(self.py, self.plan, self.assets.expr_stmt_idx)?;
                    set_attr(&expr_dict, &self.assets.keys.value, append_call.as_ptr())?;
                    self.assets.stamp_loc(&expr_dict, &self.assert_loc)?;
                    self.expl_stmts.push(expr_stmt);

                    if i < levels {
                        let cond = if is_or {
                            let (neg, neg_dict) =
                                self.assets
                                    .alloc(self.py, self.plan, self.assets.unary_op_idx)?;
                            set_attr(
                                &neg_dict,
                                &self.assets.keys.op,
                                self.markers.op_not.as_ptr(),
                            )?;
                            set_attr(&neg_dict, &self.assets.keys.operand, cond_base.as_ptr())?;
                            self.assets.stamp_loc(&neg_dict, &self.assert_loc)?;
                            neg
                        } else {
                            cond_base
                        };
                        conds.push(cond);
                    }

                    level_stmts.push(std::mem::take(&mut self.statements));
                    level_expls.push(std::mem::take(&mut self.expl_stmts));
                }

                for i in (1..=levels).rev() {
                    let inner_s = level_stmts.pop().unwrap();
                    let inner_e = level_expls.pop().unwrap();
                    let cond = &conds[i - 1];

                    let s_list = PyList::new(self.py, &inner_s)?;
                    let empty1 = PyList::empty(self.py);
                    let (if_s, if_s_dict) =
                        self.assets.alloc(self.py, self.plan, self.assets.if_idx)?;
                    set_attr(&if_s_dict, &self.assets.keys.test, cond.as_ptr())?;
                    set_attr(&if_s_dict, &self.assets.keys.body, s_list.as_ptr())?;
                    set_attr(&if_s_dict, &self.assets.keys.orelse, empty1.as_ptr())?;
                    self.assets.stamp_loc(&if_s_dict, &self.assert_loc)?;
                    level_stmts[i - 1].push(if_s);

                    let e_list = PyList::new(self.py, &inner_e)?;
                    let empty2 = PyList::empty(self.py);
                    let (if_e, if_e_dict) =
                        self.assets.alloc(self.py, self.plan, self.assets.if_idx)?;
                    set_attr(&if_e_dict, &self.assets.keys.test, cond.as_ptr())?;
                    set_attr(&if_e_dict, &self.assets.keys.body, e_list.as_ptr())?;
                    set_attr(&if_e_dict, &self.assets.keys.orelse, empty2.as_ptr())?;
                    self.assets.stamp_loc(&if_e_dict, &self.assert_loc)?;
                    level_expls[i - 1].push(if_e);
                }

                self.statements = saved_stmts;
                self.expl_stmts = saved_expl;
                self.statements.extend(level_stmts.pop().unwrap());
                self.expl_stmts.extend(level_expls.pop().unwrap());

                let is_or_int = if is_or {
                    self.assets.consts.int_one.as_ptr()
                } else {
                    self.assets.consts.int_zero.as_ptr()
                };
                let is_or_const =
                    self.assets
                        .make_constant(self.py, self.plan, is_or_int, &self.assert_loc)?;
                let expl_template = self.assets.make_helper(
                    self.py,
                    self.plan,
                    self.markers,
                    &self.assets.consts.format_boolop,
                    &[expl_list, is_or_const],
                    &self.assert_loc,
                )?;
                let popped = self.pop_format_context(&expl_template)?;
                let expl_param = self.explanation_param(popped);
                let final_res = self.assets.make_name_load(
                    self.py,
                    self.plan,
                    self.markers,
                    res_var_py.as_ptr(),
                    &self.assert_loc,
                )?;
                Ok(VisitOut {
                    expr: final_res,
                    name_id: Some(res_var_str),
                    expl: expl_param,
                })
            }
            ExprKind::UnaryOp {
                op,
                prefix,
                operand,
            } => {
                let op_out = self.visit(*operand, scope_map)?;
                let (u_obj, u_dict) =
                    self.assets
                        .alloc(self.py, self.plan, self.assets.unary_op_idx)?;
                set_attr(&u_dict, &self.assets.keys.op, op.as_ptr())?;
                set_attr(&u_dict, &self.assets.keys.operand, op_out.expr.as_ptr())?;
                self.assets.stamp_loc(&u_dict, &loc)?;
                let (var_id, res) = self.assign(&u_obj, &loc)?;
                Ok(VisitOut {
                    expr: res,
                    name_id: Some(var_id),
                    expl: format!("{prefix}{}", op_out.expl),
                })
            }
            ExprKind::BinOp {
                left,
                op,
                symbol,
                right,
            } => {
                let right_slice = std::slice::from_ref(&*right);
                let (left_out, _) = self.visit_operand(*left, right_slice, scope_map)?;
                let right_out = self.visit(*right, scope_map)?;
                let (b_obj, b_dict) =
                    self.assets
                        .alloc(self.py, self.plan, self.assets.bin_op_idx)?;
                set_attr(&b_dict, &self.assets.keys.left, left_out.expr.as_ptr())?;
                set_attr(&b_dict, &self.assets.keys.op, op.as_ptr())?;
                set_attr(&b_dict, &self.assets.keys.right, right_out.expr.as_ptr())?;
                self.assets.stamp_loc(&b_dict, &loc)?;
                let (var_id, res) = self.assign(&b_obj, &loc)?;
                Ok(VisitOut {
                    expr: res,
                    name_id: Some(var_id),
                    expl: format!("({} {symbol} {})", left_out.expl, right_out.expl),
                })
            }
            ExprKind::Call {
                func,
                args,
                keywords,
            } => {
                let mut operands = Vec::with_capacity(args.len() + keywords.len());
                if self.is_920 {
                    operands.extend(args.iter().cloned());
                    operands.extend(keywords.iter().map(|k| k.value.clone()));
                }
                let (func_out, _) = self.visit_operand(*func, &operands, scope_map)?;
                let mut arg_expls = Vec::with_capacity(args.len() + keywords.len());
                let mut new_args = Vec::with_capacity(args.len());
                let mut new_kwargs = Vec::with_capacity(keywords.len());

                let args_len = args.len();
                for (i, mut arg_node) in args.into_iter().enumerate() {
                    if !self.is_920 {
                        let override_opt = match arg_node.kind {
                            ExprKind::Name { ref id, .. } => scope_map.get(id).cloned(),
                            _ => None,
                        };
                        if let Some(overwritten) = override_opt {
                            arg_node = overwritten;
                        }
                    }
                    let later = if self.is_920 { &operands[i + 1..] } else { &[] };
                    let (arg_out, _) = self.visit_operand(arg_node, later, scope_map)?;
                    arg_expls.push(arg_out.expl);
                    new_args.push(arg_out.expr);
                }

                for (j, mut kw) in keywords.into_iter().enumerate() {
                    if !self.is_920 {
                        let override_opt = match kw.value.kind {
                            ExprKind::Name { ref id, .. } => scope_map.get(id).cloned(),
                            _ => None,
                        };
                        if let Some(replacement) = override_opt {
                            set_attr(
                                &kw.kw_dict,
                                &self.assets.keys.value,
                                replacement.raw.as_ptr(),
                            )?;
                            kw.value = replacement;
                        }
                    }
                    let later = if self.is_920 {
                        &operands[args_len + j + 1..]
                    } else {
                        &[]
                    };
                    let (kw_out, _) = self.visit_operand(kw.value, later, scope_map)?;
                    let (kw_obj, kw_dict) =
                        self.assets
                            .alloc(self.py, self.plan, self.assets.keyword_idx)?;
                    let arg_ptr = kw
                        .arg
                        .as_ref()
                        .map_or(self.py.None().as_ptr(), |(_, py_s)| py_s.as_ptr());
                    set_attr(&kw_dict, &self.assets.keys.arg, arg_ptr)?;
                    set_attr(&kw_dict, &self.assets.keys.value, kw_out.expr.as_ptr())?;
                    self.assets.stamp_loc(&kw_dict, &self.assert_loc)?;
                    new_kwargs.push(kw_obj);

                    match kw.arg {
                        Some((ref arg_name, _)) if !arg_name.is_empty() => {
                            arg_expls.push(format!("{arg_name}={}", kw_out.expl));
                        }
                        _ => {
                            arg_expls.push(format!("**{}", kw_out.expl));
                        }
                    }
                }

                let call_expl = format!("{}({})", func_out.expl, arg_expls.join(", "));
                let args_py = PyList::new(self.py, &new_args)?;
                let kwargs_py = PyList::new(self.py, &new_kwargs)?;
                let new_call = self.assets.make_call(
                    self.py,
                    self.plan,
                    func_out.expr.as_ptr(),
                    &args_py,
                    &kwargs_py,
                    &loc,
                )?;
                let (var_id, res) = self.assign(&new_call, &loc)?;
                let disp = self.display(&res)?;
                let res_expl = self.explanation_param(disp);
                let outer_expl = format!("{res_expl}\n{{{res_expl} = {call_expl}\n}}");
                Ok(VisitOut {
                    expr: res,
                    name_id: Some(var_id),
                    expl: outer_expl,
                })
            }
            ExprKind::Starred { value, ctx } => {
                let val_out = self.visit(*value, scope_map)?;
                let (st_obj, st_dict) =
                    self.assets
                        .alloc(self.py, self.plan, self.assets.starred_idx)?;
                set_attr(&st_dict, &self.assets.keys.value, val_out.expr.as_ptr())?;
                set_attr(&st_dict, &self.assets.keys.ctx, ctx.as_ptr())?;
                self.assets.stamp_loc(&st_dict, &self.assert_loc)?;
                Ok(VisitOut {
                    expr: st_obj,
                    name_id: None,
                    expl: format!("*{}", val_out.expl),
                })
            }
            ExprKind::AttributeLoad {
                value,
                attr,
                attr_py,
            } => {
                let val_out = self.visit(*value, scope_map)?;
                let new_attr = self.assets.make_attribute_load(
                    self.py,
                    self.plan,
                    self.markers,
                    val_out.expr.as_ptr(),
                    attr_py.as_ptr(),
                    &loc,
                )?;
                let (var_id, res) = self.assign(&new_attr, &loc)?;
                let disp = self.display(&res)?;
                let res_expl = self.explanation_param(disp);
                let expl = format!("{res_expl}\n{{{res_expl} = {}.{attr}\n}}", val_out.expl);
                Ok(VisitOut {
                    expr: res,
                    name_id: Some(var_id),
                    expl,
                })
            }
            ExprKind::Compare {
                comp_dict,
                mut left,
                ops,
                mut comparators,
            } => {
                self.push_format_context();
                if !self.is_920 {
                    match &left.kind {
                        ExprKind::Name { id, .. } => {
                            if let Some(overwritten) = scope_map.get(id) {
                                let replacement = overwritten.clone();
                                set_attr(
                                    &comp_dict,
                                    &self.assets.keys.left,
                                    replacement.raw.as_ptr(),
                                )?;
                                *left = replacement;
                            }
                        }
                        ExprKind::NamedExpr { target_id, .. } => {
                            scope_map.insert(target_id.clone(), (*left).clone());
                        }
                        _ => {}
                    }
                }

                let left_is_comp_or_bool = left.schema_idx == self.assets.compare_idx
                    || left.schema_idx == self.assets.bool_op_idx;
                let left_is_named_expr = left.schema_idx == self.assets.named_expr_idx;
                let (mut left_out, left_loc) =
                    self.visit_operand(*left, &comparators, scope_map)?;
                if left_is_comp_or_bool {
                    left_out.expl = format!("({})", left_out.expl);
                }
                if self.is_920
                    && left_is_named_expr
                    && left_out.expr.get_type_ptr()
                        == self.plan.schemas[self.assets.named_expr_idx]
                            .ty
                            .bind(self.py)
                            .as_type_ptr()
                {
                    let (var_id, assigned) = self.assign(&left_out.expr, &left_loc)?;
                    left_out.expr = assigned;
                    left_out.name_id = Some(var_id);
                }

                let num_ops = ops.len();
                let mut load_names = Vec::with_capacity(num_ops);
                let mut load_name_ids = Vec::with_capacity(num_ops);
                let mut store_names = Vec::with_capacity(num_ops);
                for _ in 0..num_ops {
                    let (v_str, v_py) = self.variable();
                    load_names.push(self.assets.make_name_load(
                        self.py,
                        self.plan,
                        self.markers,
                        v_py.as_ptr(),
                        &self.assert_loc,
                    )?);
                    load_name_ids.push(v_str);
                    store_names.push(self.assets.make_name_store(
                        self.py,
                        self.plan,
                        self.markers,
                        v_py.as_ptr(),
                        &self.assert_loc,
                    )?);
                }

                let mut expls = Vec::with_capacity(num_ops);
                let mut syms = Vec::with_capacity(num_ops);
                let mut results = Vec::with_capacity(num_ops + 1);
                results.push(left_out.expr.clone());

                let mut cur_res = left_out.expr;
                let mut cur_name_id = left_out.name_id;
                let mut cur_expl = left_out.expl;

                for (i, (op_obj, sym)) in ops.into_iter().enumerate() {
                    if !self.is_920 {
                        if let Some(ref left_id) = cur_name_id {
                            let matched = match &comparators[i].kind {
                                ExprKind::NamedExpr { target_id, .. } => target_id == left_id,
                                _ => false,
                            };
                            if matched {
                                let orig_name = left_id.clone();
                                let (temp_str, temp_py) = self.variable();
                                if let ExprKind::NamedExpr {
                                    target_dict,
                                    target_id,
                                    target_id_py,
                                } = &mut comparators[i].kind
                                {
                                    set_attr(target_dict, &self.assets.keys.id, temp_py.as_ptr())?;
                                    *target_id = temp_str;
                                    *target_id_py = temp_py;
                                }
                                scope_map.insert(orig_name, comparators[i].clone());
                            }
                        }
                    }

                    let next_node = comparators[i].clone();
                    let next_is_comp_or_bool = next_node.schema_idx == self.assets.compare_idx
                        || next_node.schema_idx == self.assets.bool_op_idx;
                    let next_is_named_expr = next_node.schema_idx == self.assets.named_expr_idx;
                    let (mut next_out, next_loc) =
                        self.visit_operand(next_node, &comparators[i + 1..], scope_map)?;
                    if next_is_comp_or_bool {
                        next_out.expl = format!("({})", next_out.expl);
                    }
                    if self.is_920
                        && next_is_named_expr
                        && next_out.expr.get_type_ptr()
                            == self.plan.schemas[self.assets.named_expr_idx]
                                .ty
                                .bind(self.py)
                                .as_type_ptr()
                    {
                        let (var_id, assigned) = self.assign(&next_out.expr, &next_loc)?;
                        next_out.expr = assigned;
                        next_out.name_id = Some(var_id);
                    }

                    results.push(next_out.expr.clone());
                    syms.push(self.assets.make_constant(
                        self.py,
                        self.plan,
                        PyString::intern(self.py, sym).as_ptr(),
                        &self.assert_loc,
                    )?);
                    let step_expl = format!("{cur_expl} {sym} {}", next_out.expl);
                    expls.push(self.assets.make_constant(
                        self.py,
                        self.plan,
                        PyString::new(self.py, &step_expl).as_ptr(),
                        &self.assert_loc,
                    )?);

                    let single_op = PyList::new(self.py, [&op_obj])?;
                    let single_comp = PyList::new(self.py, [&next_out.expr])?;
                    let (cmp_obj, cmp_dict) =
                        self.assets
                            .alloc(self.py, self.plan, self.assets.compare_idx)?;
                    set_attr(&cmp_dict, &self.assets.keys.left, cur_res.as_ptr())?;
                    set_attr(&cmp_dict, &self.assets.keys.ops, single_op.as_ptr())?;
                    set_attr(
                        &cmp_dict,
                        &self.assets.keys.comparators,
                        single_comp.as_ptr(),
                    )?;
                    self.assets.stamp_loc(&cmp_dict, &loc)?;

                    let store_targets = PyList::new(self.py, [&store_names[i]])?;
                    let assign_cmp = self.assets.make_assign(
                        self.py,
                        self.plan,
                        &store_targets,
                        cmp_obj.as_ptr(),
                        &self.assert_loc,
                    )?;
                    self.statements.push(assign_cmp);

                    cur_res = next_out.expr;
                    cur_name_id = next_out.name_id;
                    cur_expl = next_out.expl;
                }

                let make_tuple = |items: &[Bound<'py, PyAny>]| -> PyResult<Bound<'py, PyAny>> {
                    let elts = PyList::new(self.py, items)?;
                    let (t_obj, t_dict) =
                        self.assets
                            .alloc(self.py, self.plan, self.assets.tuple_idx)?;
                    set_attr(&t_dict, &self.assets.keys.elts, elts.as_ptr())?;
                    set_attr(
                        &t_dict,
                        &self.assets.keys.ctx,
                        self.markers.ctx_load.as_ptr(),
                    )?;
                    self.assets.stamp_loc(&t_dict, &self.assert_loc)?;
                    Ok(t_obj)
                };

                let syms_t = make_tuple(&syms)?;
                let loads_t = make_tuple(&load_names)?;
                let expls_t = make_tuple(&expls)?;
                let results_t = make_tuple(&results)?;
                let expl_call = self.assets.make_helper(
                    self.py,
                    self.plan,
                    self.markers,
                    &self.assets.consts.call_reprcompare,
                    &[syms_t, loads_t, expls_t, results_t],
                    &self.assert_loc,
                )?;

                let (res, res_name_id) = if num_ops > 1 {
                    let and_vals = PyList::new(self.py, &load_names)?;
                    let (b_obj, b_dict) =
                        self.assets
                            .alloc(self.py, self.plan, self.assets.bool_op_idx)?;
                    set_attr(&b_dict, &self.assets.keys.op, self.markers.op_and.as_ptr())?;
                    set_attr(&b_dict, &self.assets.keys.values, and_vals.as_ptr())?;
                    self.assets.stamp_loc(&b_dict, &self.assert_loc)?;
                    (b_obj, None)
                } else {
                    (
                        load_names.into_iter().next().unwrap(),
                        load_name_ids.into_iter().next(),
                    )
                };

                let popped = self.pop_format_context(&expl_call)?;
                let expl_param = self.explanation_param(popped);
                Ok(VisitOut {
                    expr: res,
                    name_id: res_name_id,
                    expl: expl_param,
                })
            }
            ExprKind::Other => {
                let (var_id, res) = self.assign(&raw, &loc)?;
                let disp = self.display(&res)?;
                let expl = self.explanation_param(disp);
                Ok(VisitOut {
                    expr: res,
                    name_id: Some(var_id),
                    expl,
                })
            }
        }
    }
}

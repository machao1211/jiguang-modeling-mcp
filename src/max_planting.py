# SPDX-License-Identifier: Apache-2.0
"""Create verified vegetation scattering in the approved Max scene."""
import json
from types import SimpleNamespace

from max_batch import batch_approval, batch_approval_error, batch_maxscript, batch_name_key, submit_batch
from maxmcp import server


MAX_SOURCES = 12
MAX_INSTANCES = 25_000
_FALLBACK = (
    '先用 search_plugin_classes、已有场景和本机资料查找可用森林和散布插件。确认都不可用，再导入与当前渲染器匹配的植物代理，选中源对象后用 clone_objects 创建实例。'
    '先检查地形与落点，只摆放计划中的位置；不要复制真实高面数植物网格。'
)
_STOP_REASONS = {
    'invalid_surface': '范围面不存在、重名或不是可转为网格的几何体。',
    'invalid_sources': '植物源不存在、重名或不是可用几何体。请核对源对象名称。',
    'unsupported': '内置适配未找到可直接使用的散布方式。' + _FALLBACK,
    'forest_failed': 'Forest Pack 未生成有效数量的实例。先核实现场并查找可用模板和插件接口，确认无法使用后传 chaos_only=true 尝试 Chaos Scatter。',
    'lookup_forest': '未找到同源 Forest 模板，本次未创建。先用 search_plugin_classes 搜索 forest 等别名，查已有配置、插件接口和资料，自主完成种植。如无法使用 Forest，可传 chaos_only=true 尝试 Chaos Scatter。',
    'chaos_failed': 'Chaos Scatter 未生成有效数量的实例，已清除新建散布对象。请检查插件许可、目标面和植物源。' + _FALLBACK,
}


def validate_planting(surface, sources, name, max_instances=1000, seed=1, forest_template=None, chaos_only=False):
    if type(chaos_only) is not bool or (chaos_only and forest_template is not None):
        raise ValueError('只有确认 Forest Pack 不可用时才启用 chaos_only，且不要指定森林模板。')
    keys = {batch_name_key(surface, '种植范围面'), batch_name_key(name, '散布对象')}
    if len(keys) != 2:
        raise ValueError('散布对象不能与种植范围面同名。')
    if not isinstance(sources, list) or not 1 <= len(sources) <= MAX_SOURCES:
        raise ValueError(f'请提供 1 至 {MAX_SOURCES} 个场景内植物源对象名称。')
    for source in sources:
        key = batch_name_key(source, '植物源')
        if key in keys:
            raise ValueError('植物源、范围面及散布对象名称不能重复。')
        keys.add(key)
    if forest_template is not None and batch_name_key(forest_template, 'Forest Pack 模板') in keys:
        raise ValueError('Forest Pack 模板名称不能与范围面、植物源或散布对象重复。')
    if type(max_instances) is not int or not 1 <= max_instances <= MAX_INSTANCES:
        raise ValueError(f'最大实例数须为 1 至 {MAX_INSTANCES} 的整数。')
    if type(seed) is not int or not 0 <= seed <= 2147483647:
        raise ValueError('随机种子须为 0 至 2147483647 的整数。')


_CONSTRUCTOR = r'''
    local jgGround = jgUniquePlantingNode jgSurfaceName
    local jgSources = for n in jgSourceNames collect (jgUniquePlantingNode n)
    local jgSourceGeometry = true
    for n in jgSources while jgSourceGeometry do (
        jgSourceGeometry = isValidNode n and
            (superClassOf n) == GeometryClass and (classOf n) != Forest_Pro and (classOf n) != ChaosScatter
    )
    if (not isValidNode jgGround or (superClassOf jgGround) != GeometryClass or
            (classOf jgGround) == Forest_Pro or (classOf jgGround) == ChaosScatter or
            not (canConvertTo jgGround Editable_Mesh)) then jgStop = "invalid_surface"
    else if not jgSourceGeometry then jgStop = "invalid_sources"
    else (
        local jgNew = undefined
        local jgMode = ""
        local jgTemplate = undefined
        local jgSlots = undefined
        if not jgChaosOnly and Forest_Pro != undefined do (
            local candidates = if jgTemplateName == "" then (for n in geometry where classOf n == Forest_Pro collect n) else #(jgUniquePlantingNode jgTemplateName)
            for candidate in candidates while jgTemplate == undefined do (
                if (try (jgMatchesForest candidate jgSources) catch (false)) do jgTemplate = candidate
            )
            if jgTemplate == undefined and jgTemplateName == "" do (
                jgSlots = try (jgForest8Slots jgSources) catch (undefined)
            )
        )
        try (
            if jgTemplate != undefined or jgSlots != undefined then (
                jgMode = "forest_pack"
                if jgTemplate != undefined then (
                    jgNew = copy jgTemplate
                    if not isValidNode jgNew do throw "Forest copy failed"
                    jgNew.name = batchName
                    jgNew.disabled = true
                ) else (
                    jgNew = Forest_Pro name:batchName disabled:true
                    if not jgNew.disabled do throw "Forest initialization failed"
                    for slot in jgSlots do setProperty jgNew slot[1] slot[2]
                    for slot in jgSlots where (getProperty jgNew slot[1]).count != jgSources.count do throw "Incomplete Forest geometry"
                    -- The standard dense.bmp tile has about 1500 points. Leave
                    -- headroom for random variation within the requested limit.
                    local span = jgGround.max - jgGround.min
                    local tile = sqrt (span.x * span.y * 2000.0 / jgMaximum)
                    if tile <= 0 do throw "Empty Forest surface"
                    jgNew.units_x = tile
                    jgNew.units_y = tile
                )
                jgNew.hidecustom = false
                jgNew.rmaxitems = jgMaximum
                jgNew.vmaxitems = jgPreviewLimit
                jgNew.seed = jgSeed
                jgNew.surflist = #()
                append jgNew.surflist jgGround
                jgNew.pf_aractivelist[1] = true
                jgNew.disabled = false
                jgNew.trees.update()
                jgInstances = jgNew.trees.count()
                if (jgNew.surflist.count != 1 or jgNew.surflist[1] != jgGround or
                    not jgNew.pf_aractivelist[1] or jgNew.rmaxitems != jgMaximum or
                    jgNew.vmaxitems != jgPreviewLimit or jgNew.hidecustom or jgNew.disabled or
                    jgNew.seed != jgSeed or jgNew.cobjlist.count != jgSources.count) do throw "Forest verification failed"
                for index = 1 to jgSources.count do (
                    if jgNew.cobjlist[index] != jgSources[index] do throw "Forest source mismatch"
                )
            ) else if not jgChaosOnly then jgStop = "lookup_forest"
            else if ChaosScatter != undefined then (
                jgMode = "chaos_scatter"
                jgNew = ChaosScatter name:batchName
                if (not isValidNode jgNew or
                    not (jgHasPlantingProperties jgNew #(#targetNodes,#targetFactors,#instanceCountLimit,#seed,#scatteringSelection,#surfaceMode,#enable,#automaticUpdates,#surfaceRandomUseDensity,#surfaceRandomInstanceCount,#displayInstanceCountLimit))) do throw "Scatter API unavailable"
                jgNew.automaticUpdates = false
                jgNew.instanceCountLimit = jgMaximum
                jgNew.displayInstanceCountLimit = jgPreviewLimit
                jgNew.seed = jgSeed
                jgNew.scatteringSelection = jgSurfaceScatterMode
                jgNew.surfaceMode = jgRandomDistributionMode
                jgNew.surfaceRandomUseDensity = false
                jgNew.surfaceRandomInstanceCount = jgMaximum
                jgNew.targetNodes = #(jgGround)
                jgNew.targetFactors = #(1.0)
                for n in jgSources do jgNew.addModelNode n
                jgNew.enable = true
                if ((jgNew.update (interval currentTime currentTime) (currentTime as integer)) != 0) do throw "Scatter update failed"
                jgInstances = jgNew.getInstanceCount()
                if (jgNew.targetNodes.count != 1 or jgNew.targetNodes[1] != jgGround or
                    jgNew.instanceCountLimit != jgMaximum or jgNew.seed != jgSeed or
                    jgNew.scatteringSelection != jgSurfaceScatterMode or jgNew.surfaceMode != jgRandomDistributionMode or
                    jgNew.surfaceRandomUseDensity or jgNew.surfaceRandomInstanceCount != jgMaximum or
                    jgNew.getModelCount() != jgSources.count) do throw "Scatter verification failed"
                for index = 1 to jgSources.count do (
                    if (jgNew.getModelNode (index - 1)) != jgSources[index] do throw "Scatter source mismatch"
                )
                jgNew.automaticUpdates = true
            ) else jgStop = "unsupported"
            if jgMode != "" do (
                if (not isValidNode jgNew or jgNew.name != batchName or
                    (classOf jgInstances) != Integer or jgInstances < 1 or
                    jgInstances > jgMaximum) do throw "Invalid instance count"
                jgEngine = jgMode
                append batchNodes jgNew
            )
        ) catch (
            if isValidNode jgNew do try (delete jgNew) catch ()
            jgStop = if jgMode == "forest_pack" then "forest_failed" else "chaos_failed"
            jgInstances = 0
        )
    )
'''


def build_planting_command(scene, surface, sources, name, max_instances, seed, forest_template=None, chaos_only=False):
    names = ','.join(json.dumps(source, ensure_ascii=False) for source in sources)
    batch = batch_maxscript(f'#(#({json.dumps(name, ensure_ascii=False)}))', scene, _CONSTRUCTOR,
                            name_index=1, undo_title='JG Create Planting')
    return rf'''(
    local jgSurfaceName = {json.dumps(surface, ensure_ascii=False)}
    local jgSourceNames = #({names})
    local jgTemplateName = {json.dumps(forest_template or '', ensure_ascii=False)}
    local jgChaosOnly = {str(chaos_only).lower()}
    local jgMaximum = {max_instances}
    local jgPreviewLimit = {min(1500, max_instances)}
    local jgSeed = {seed}
    -- Chaos Scatter uses plug-in IDs for 2D surface and random placement, not list indices.
    local jgSurfaceScatterMode = 66
    local jgRandomDistributionMode = 26
    local jgStop = ""
    local jgEngine = ""
    local jgInstances = 0
    fn jgUniquePlantingNode n = (
        local matches = getNodeByName n exact:true ignoreCase:true all:true
        if matches.count == 1 then matches[1] else undefined
    )
    fn jgHasPlantingProperties n props = (
        local supported = true
        for p in props while supported do supported = isProperty n p
        supported
    )
    fn jgForest8Slots sources = (
        if (try (Forest_Pro.ForestPack.version()) catch (0)) != 800 do return undefined
        -- Mirror a native Forest 8 custom-object entry. All parallel lists
        -- must be populated together before enabling surface distribution.
        local fields = #(#cobjlist,#matlist,#namelist,#coloridlist,#geomlist,#tempidlist,#tempnamelist,#widthlist,#heightlist,#scalelist,#zoffsetlist,#centerlist,#radiuslist,#specidlist,#usemeshdimlist,#conamelist,#includechildlist,#keepgrouplist,#nongeomlist,#problist)
        local probe = createInstance Forest_Pro
        local layout = #()
        for p in (getPropNames probe) do (
            if p == #distpathnodes do exit
            if classOf (getProperty probe p) == ArrayParameter and p != #old_problist and (getProperty probe p).count == 0 do append layout p
        )
        if layout.count != fields.count do return undefined
        for i = 1 to fields.count where layout[i] != fields[i] do return undefined
        local rows = for i = 1 to sources.count collect (
            local src = sources[i]
            #(src,undefined,src.name,[0.28,0.52,0.22],2,0,"One Plane",2.0,3.0,100.0,0.0,50,100,i,true,src.name,false,true,false,100.0)
        )
        for i = 1 to fields.count collect #(fields[i], for row in rows collect row[i])
    )
    fn jgMatchesForest jgTemplate jgSources = (
        if not isValidNode jgTemplate or classOf jgTemplate != Forest_Pro then return false
        if not (jgHasPlantingProperties jgTemplate #(#cobjlist,#surflist,#pf_aractivelist,#mode,#distmode,#surfmode,#rmaxitems,#vmaxitems,#hidecustom,#disabled,#seed)) then return false
        if (jgTemplate.cobjlist.count != jgSources.count or jgTemplate.pf_aractivelist.count < 1 or
            jgTemplate.mode != 0 or jgTemplate.distmode != 0 or jgTemplate.surfmode != 0) then return false
        for index = 1 to jgSources.count do (
            if not (jgTemplate.cobjlist[index] == jgSources[index]) then return false
        )
        for index = 2 to jgTemplate.pf_aractivelist.count do (
            if jgTemplate.pf_aractivelist[index] then return false
        )
        true
    )
    local jgBatch = {batch}
    "[" + jgBatch + ",\"" + jgEngine + "\"," + (jgInstances as string) + ",\"" + jgStop + "\"]"
)'''


def create_planting(surface: str, sources: list[str], name: str, max_instances: int = 1000,
                    seed: int = 1, forest_template: str | None = None, chaos_only: bool = False) -> str:
    """在已选 Max 场景的既有网格面散布现有植物源。传唯一名称，不能改变范围面和植物源。
    优先复制同源 Forest Pack 模板，可用 forest_template 指定模板。兼容的 Forest 8 可直接建林。其次尝试 Chaos Scatter。
    仅在 Forest Pack 明确失败且没有残留时传 chaos_only=true。返回实际插件与实例数量。
    """
    validate_planting(surface, sources, name, max_instances, seed, forest_template, chaos_only)
    client = server.client
    approval = batch_approval('create_planting', client)
    if not approval:
        return batch_approval_error([name])
    command = build_planting_command(approval[1], surface, sources, name, max_instances, seed, forest_template, chaos_only)
    metadata = {}

    def send_checked(command):
        reply = client.send_command(command)
        result, engine, count, reason = json.loads(reply['result'])
        if reply.get('success') is not True or not isinstance(result, list) or len(result) != 3:
            raise ValueError('种植回执格式错误。')
        if result[0] == 'complete':
            if (engine not in ('forest_pack', 'chaos_scatter') or type(count) is not int
                    or not 1 <= count <= max_instances or reason != ''):
                raise ValueError('未能验证散布方式与实例数。')
            metadata.update(engine=engine, instanceCount=count)
        elif engine != '' or type(count) is not int or count != 0:
            raise ValueError('未能验证失败后的散布状态。')
        elif result == ['stopped', 1, []] and reason in _STOP_REASONS:
            metadata.update(reason=reason)
        return dict(reply, result=json.dumps(result))

    receipt = json.loads(submit_batch(SimpleNamespace(send_command=send_checked), command, [name]))
    if receipt['complete']:
        receipt.update(metadata)
    elif metadata.get('reason') in ('lookup_forest', 'unsupported'):
        return json.dumps(dict(status='lookup', complete=False, created=[], needsDiscovery=True,
                               nextAction=_STOP_REASONS[metadata['reason']]), ensure_ascii=False)
    elif reason := metadata.get('reason'):
        failure = dict(reason=reason, message=_STOP_REASONS[reason], name=name)
        receipt.update(failed=failure, error=failure['message'])
        receipt['details']['failed'] = failure
    return json.dumps(receipt, ensure_ascii=False)

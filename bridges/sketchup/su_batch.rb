# frozen_string_literal: true
require_relative 'su_draw'
require_relative 'su_views'

module JGSketchUp
  # The script receives only a new group's entities. A correction can replace
  # the last committed batch, never an arbitrary entity supplied by the model.
  def self.draw_batch(args)
    name = args.fetch('name')
    raise '批次名称无效' unless name.is_a?(String) && !name.strip.empty? && name.size <= 80
    key = args.fetch('replace_key', '')
    unless key.empty?
      prior = @last_batch
      unless prior && prior[:session] == @session && prior[:key] == key && prior[:revision] == @revision
        raise '原批次已变化，不能替换。请先读取场景。'
      end
      old = @model.entities.find { |e| e.entityID == prior[:id] }
      raise '原批次已失效或被锁定' unless old.is_a?(Sketchup::Group) && old.valid? && !old.locked?
    end
    group = @model.entities.add_group
    group.name = name
    output = Drawing.run(group.entities, args.fetch('code'))
    raise '批次没有有效几何体' unless group.valid? && !group.entities.empty? && !group.bounds.empty?
    old.erase! if old
    details = info(group)
    { 'created' => [details], 'replaced' => old ? [prior[:id]] : [], 'stdout' => output,
      'entity_count' => group.entities.length, 'replace_key' => SecureRandom.hex(16) }
  end

  def self.remember_batch(data)
    @last_batch = { session: @session, revision: @revision, key: data.fetch('replace_key'),
                    id: data.fetch('created').first.fetch('id') }
  end

  def self.top_level_targets(ids)
    raise '请指定 1 至 50 个顶层群组或组件 id' unless ids.is_a?(Array) && ids.length.between?(1, 50)

    by_id = {}
    @model.entities.each do |entity|
      next unless entity.valid? && (entity.is_a?(Sketchup::Group) || entity.is_a?(Sketchup::ComponentInstance))

      by_id[entity.entityID] = entity
    end
    seen = {}
    ids.map do |raw|
      raise '无效的实体 id' unless raw.is_a?(Integer) && raw.positive? && !seen[raw]

      seen[raw] = true
      entity = by_id[raw]
      raise "未找到顶层群组或组件 #{raw}" unless entity
      raise "实体 #{raw} 已锁定，未修改" if entity.locked?

      entity
    end
  end

  def self.transform_entities(args)
    entities = top_level_targets(args.fetch('entity_ids'))
    translate = args['translate_mm']
    delta = translate ? vector(vec(translate, -Float::MAX, Float::MAX)) : nil
    yaw = args.fetch('rotate_z_deg', 0)
    scale = args.fetch('scale', 1)
    hidden = args['hidden']
    raise '缩放倍率无效' unless scale.is_a?(Numeric) && scale.positive? && scale.to_f.finite?
    raise '旋转角度无效' unless yaw.is_a?(Numeric) && yaw.to_f.finite?
    raise '显隐参数须为布尔值' unless hidden.nil? || hidden.equal?(true) || hidden.equal?(false)

    updated = entities.map do |entity|
      bounds = entity.bounds
      pivot = bounds.empty? ? ORIGIN : Geom::Point3d.new(bounds.center.x, bounds.center.y, bounds.min.z)
      tr = Geom::Transformation.new
      tr = Geom::Transformation.scaling(pivot, scale, scale, scale) * tr unless scale == 1
      tr = Geom::Transformation.rotation(pivot, Z_AXIS, (yaw % 360).degrees) * tr unless yaw.zero?
      tr = Geom::Transformation.translation(delta) * tr if delta && delta.length > 0
      entity.transform!(tr) unless tr.identity?
      entity.hidden = hidden unless hidden.nil?
      info(entity)
    end
    { 'updated' => updated }
  end

  def self.delete_entities(args)
    entities = top_level_targets(args.fetch('entity_ids'))
    ids = entities.map(&:entityID)
    entities.each(&:erase!)
    { 'deleted' => ids }
  end
end

module JGSketchUp
  def self.scene_info(req)
    offset = req.fetch('offset', 0)
    keyword = req.fetch('keyword', '')
    raise '搜索词无效' unless keyword.is_a?(String) && keyword.length <= 128

    state = scene
    keyword = nfc(keyword.strip).downcase
    matches = ->(fields) { fields.compact.any? { |field| nfc(field).downcase.include?(keyword) } }
    entities = @model.entities
    tags = cmd_list_tags({})
    materials = cmd_list_materials({})
    unless keyword.empty?
      entities = entities.select do |entity|
        fields = [entity.entityID.to_s, entity.typename]
        fields << entity.name if entity.respond_to?(:name)
        fields << entity.definition.name if holder?(entity)
        fields << tag_name(entity.layer) if entity.respond_to?(:layer)
        fields << entity.material&.display_name if entity.respond_to?(:material)
        matches.call(fields)
      end
      tags = tags.select { |tag| matches.call(tag.values_at('name', 'folder')) }
      materials = materials.select { |material| matches.call(material.values_at('name', 'display_name')) }
    end

    entity_page = page(entities, offset)
    entity_page['items'].map! { |entity| info(entity) }
    camera = @model.active_view.camera
    camera_info = { 'eye_mm' => pt_mm(camera.eye), 'target_mm' => pt_mm(camera.target),
                    'up' => camera.up.to_a, 'perspective' => camera.perspective? }
    if camera.perspective?
      camera_info['fov_deg'] = camera.fov
    else
      camera_info['height_mm'] = to_mm(camera.height)
    end
    state.merge('entities' => entity_page, 'tags' => page(tags, offset),
                'materials' => page(materials, offset), 'camera' => camera_info)
  end

  def self.capture_viewport(req)
    id = req.fetch('id')
    raise '截图编号无效' unless id.is_a?(String) && id.match?(/\A[0-9a-f]{32}\z/)
    path = File.join(@dir, id + '.png')
    raise '截图已存在' if File.exist?(path) || File.symlink?(path)

    eye = point(vec(req['eye_mm'], -Float::MAX, Float::MAX)) unless req['eye_mm'].nil?
    target = point(vec(req['target_mm'], -Float::MAX, Float::MAX)) unless req['target_mm'].nil?
    up = Geom::Vector3d.new(*vec(req['up'], -Float::MAX, Float::MAX)) unless req['up'].nil?
    ids = req.fetch('entity_ids', [])
    unless ids.is_a?(Array) && ids.size <= 50 && ids.all? { |value| value.is_a?(Integer) && value.positive? } &&
           ids.uniq.length == ids.length
      raise '请提供最多 50 个不同的顶层对象 ID'
    end

    view = @model.active_view
    if eye || target || up || !ids.empty?
      entities = []
      unless ids.empty?
        requested = ids.to_h { |value| [value, true] }
        entities = @model.entities.select { |entity| requested.key?(entity.entityID) }
        raise '未找到全部顶层对象' unless entities.size == ids.size
      end

      camera = view.camera
      temporary = Sketchup::Camera.new(camera.eye, camera.target, camera.up, camera.perspective?)
      temporary.aspect_ratio = camera.aspect_ratio
      if camera.perspective?
        temporary.fov = camera.fov
      else
        temporary.height = camera.height
      end

      if !entities.empty? && !eye
        restore_camera = camera
        view.camera = temporary
        view.zoom(entities)
        temporary = view.camera
      elsif !entities.empty? && !target
        bounds = Geom::BoundingBox.new
        entities.each { |entity| bounds.add(entity.bounds) }
        raise '聚焦对象没有可用范围' if bounds.empty?
        target = bounds.center
      end

      if eye || target || up
        from = eye || temporary.eye
        to = target || temporary.target
        direction = from.vector_to(to)
        raise '相机位置和目标不能重合' unless direction.valid?
        if up && (!up.valid? || direction.parallel?(up))
          raise '相机向上方向无效'
        end
        up ||= temporary.up
        if direction.parallel?(up)
          up = Geom::Vector3d.new(0, 0, 1)
          up = Geom::Vector3d.new(0, 1, 0) if direction.parallel?(up)
        end
        temporary.set(from, to, up)
      end
      restore_camera = camera
      view.camera = temporary
    end

    raise '未生成截图' unless view.write_image(path) && File.size?(path)
    true
  ensure
    view.camera = restore_camera if restore_camera
  end

  def self.import_asset(args)
    position = point(vec(args.fetch('position_mm'), -Float::MAX, Float::MAX))
    scale = args.fetch('scale', 1)
    yaw = args.fetch('yaw_deg', 0)
    raise '素材缩放倍率无效' unless scale.is_a?(Numeric) && scale.positive? && scale.to_f.finite?
    raise '素材角度无效' unless yaw.is_a?(Numeric) && yaw.to_f.finite?

    definition = @model.definitions.load(local_skp_path(args.fetch('path')))
    raise '素材没有可导入的几何' unless definition && definition.valid? && !definition.bounds.empty?

    rotation = Geom::Transformation.rotation(ORIGIN, Z_AXIS, (yaw % 360).degrees)
    transform = rotation * Geom::Transformation.scaling(scale, scale, scale)
    instance = @model.entities.add_instance(definition, transform)
    raise '未生成素材组件' unless instance && instance.valid?

    bounds = instance.bounds
    raise '素材组件没有可用范围' if bounds.empty?
    center = bounds.center
    bottom_center = Geom::Point3d.new(center.x, center.y, bounds.min.z)
    instance.transformation = Geom::Transformation.translation(bottom_center.vector_to(position)) * transform
    instance
  end

  def self.local_skp_path(path)
    error = '请提供本机普通 .skp 文件的绝对路径'
    raise error unless path.is_a?(String) && !path.include?("\0")
    windows = File::ALT_SEPARATOR == '\\'
    absolute = windows ? path.match?(%r{\A[A-Za-z]:[\\/][^:]*\z}) : path.start_with?('/') && !path.start_with?('//')
    raise error unless absolute && File.extname(path).casecmp?('.skp')

    path = File.expand_path(path)
    raise error unless File.lstat(path).file?

    real = File.realpath(path)
    same_path = windows ? real.tr('\\', '/').casecmp?(path) : real == path
    raise error unless same_path
    path
  rescue SystemCallError, ArgumentError, EncodingError
    raise error
  end
  private_class_method :local_skp_path
end
